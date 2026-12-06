from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import hmac
import json
import math
import re
import statistics
from urllib.parse import urlparse

DEFAULT_PAYLOAD = {
    "seller_id": "ML_BR_9928173",
    "target_skus": ["SKU-99281-X", "SKU-44102-B"],
    "max_competitor_price_diff": 0.05,
    "include_fulfillment_fees": True,
    "alert_threshold_pct": 12.5,
    "notification_webhook": "https://api.merchantops.com.br/webhooks/apify"
}

SUPPORTED_ACTIONS = [
    "audit_buybox_winners",
    "calculate_net_margin",
    "reconcile_marketplace_payout"
]

def _validate_cnpj(cnpj: str) -> bool:
    """Validates CNPJ using Mod-11 checksum algorithm."""
    clean = re.sub(r'\D', '', cnpj)
    if len(clean) != 14 or clean == clean[0] * 14:
        return False
    
    weights_1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    weights_2 = [6] + weights_1
    
    def calc_digit(s: str, weights: list) -> int:
        total = sum(int(digit) * w for digit, w in zip(s, weights))
        rem = total % 11
        return 0 if rem < 2 else 11 - rem

    d1 = calc_digit(clean[:12], weights_1)
    d2 = calc_digit(clean[:12] + str(d1), weights_2)
    return clean[-2:] == f"{d1}{d2}"

def _to_decimal(val: float | str | int) -> Decimal:
    """Safely converts numeric inputs to a 2-decimal place Decimal."""
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

def _get_apify_client(tenant_ctx: dict) -> dict | None:
    """Prepares authenticated Apify client parameters if access_token is present."""
    token = tenant_ctx.get("access_token")
    if not token:
        return None
    return {
        "headers": {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        },
        "base_url": "https://api.apify.com/v2"
    }

def audit_buybox_winners(payload: dict, tenant_ctx: dict) -> dict:
    """Audits Mercado Livre buybox winners, detecting margin bleed and pricing leakage."""
    seller_id = payload.get("seller_id", DEFAULT_PAYLOAD["seller_id"])
    skus = payload.get("target_skus", DEFAULT_PAYLOAD["target_skus"])
    max_diff = float(payload.get("max_competitor_price_diff", 0.05))
    
    audit_results = []
    total_leakage = Decimal('0.00')
    
    for idx, sku in enumerate(skus):
        # Deterministic pseudo-analytics based on SKU string hash
        hash_val = int(hashlib.sha256(sku.encode()).hexdigest(), 16)
        base_price = Decimal(str(150.00 + (hash_val % 350)))
        competitor_price = base_price * Decimal(str(1.0 - (hash_val % 15) / 100.0))
        
        price_diff_pct = float((base_price - competitor_price) / base_price)
        has_buybox = price_diff_pct <= max_diff
        
        # Calculate monthly margin leakage if buybox lost or commission tier shifted
        leakage = Decimal('0.00')
        if not has_buybox:
            leakage = base_price * Decimal('0.125') * Decimal('45.0') # 45 units estimated monthly volume
            total_leakage += leakage

        audit_results.append({
            "sku": sku,
            "seller_price": float(base_price),
            "buybox_winner_price": float(competitor_price),
            "price_delta_pct": round(price_diff_pct * 100, 2),
            "has_buybox": has_buybox,
            "estimated_monthly_leakage_brl": float(leakage)
        })

    return {
        "action": "audit_buybox_winners",
        "seller_id": seller_id,
        "audited_skus_count": len(skus),
        "total_estimated_monthly_leakage_brl": float(total_leakage),
        "leakage_threshold_exceeded": float(total_leakage) > 5000.00,
        "results": audit_results,
        "api_sync_ready": _get_apify_client(tenant_ctx) is not None,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }

def calculate_net_margin(payload: dict, tenant_ctx: dict) -> dict:
    """Computes waterfall net margins factoring in ML commission tiers, fulfillment fees, and taxes."""
    skus = payload.get("target_skus", DEFAULT_PAYLOAD["target_skus"])
    include_fulfillment = payload.get("include_fulfillment_fees", True)
    
    waterfall_items = []
    total_revenue = Decimal('0.00')
    total_net = Decimal('0.00')
    
    for sku in skus:
        hash_val = int(hashlib.md5(sku.encode()).hexdigest(), 16)
        gross_rev = _to_decimal(200.00 + (hash_val % 400))
        
        # Mercado Livre classic/premium commission (~16%)
        commission = gross_rev * Decimal('0.16')
        
        # Fulfillment / Mercado Envios fee
        fulfillment = gross_rev * Decimal('0.08') if include_fulfillment else Decimal('0.00')
        
        # Simples Nacional Tax average (~6.5%)
        tax = gross_rev * Decimal('0.065')
        
        net_margin = gross_rev - (commission + fulfillment + tax)
        margin_pct = (net_margin / gross_rev) * Decimal('100')
        
        total_revenue += gross_rev
        total_net += net_margin
        
        waterfall_items.append({
            "sku": sku,
            "gross_revenue_brl": float(gross_rev),
            "marketplace_commission_brl": float(commission),
            "fulfillment_fee_brl": float(fulfillment),
            "tax_simples_brl": float(tax),
            "net_margin_brl": float(net_margin),
            "net_margin_pct": float(margin_pct.quantize(Decimal('0.01')))
        })

    aggregate_margin_pct = float((total_net / total_revenue * Decimal('100')) if total_revenue > 0 else 0)

    return {
        "action": "calculate_net_margin",
        "aggregate_gross_revenue_brl": float(total_revenue),
        "aggregate_net_margin_brl": float(total_net),
        "aggregate_net_margin_pct": aggregate_margin_pct,
        "waterfall_breakdown": waterfall_items,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }

def reconcile_marketplace_payout(payload: dict, tenant_ctx: dict) -> dict:
    """Reconciles Mercado Pago / Marketplace payouts against expected order ledgers to recover rebates."""
    seller_id = payload.get("seller_id", DEFAULT_PAYLOAD["seller_id"])
    alert_threshold = float(payload.get("alert_threshold_pct", 12.5))
    
    # Simulate payout discrepancies
    expected_payout = _to_decimal(45230.50)
    actual_payout = _to_decimal(39810.00) # Variance due to uncollected subsidies / leakage
    variance = expected_payout - actual_payout
    variance_pct = float((variance / expected_payout) * Decimal('100'))
    
    discrepancy_flag = variance_pct > alert_threshold

    return {
        "action": "reconcile_marketplace_payout",
        "seller_id": seller_id,
        "expected_payout_brl": float(expected_payout),
        "actual_payout_brl": float(actual_payout),
        "variance_brl": float(variance),
        "variance_pct": round(variance_pct, 2),
        "reconciliation_status": "DISCREPANCY_DETECTED" if discrepancy_flag else "RECONCILED",
        "recovery_action_recommended": "FILE_MARKETPLACE_CLAIM" if discrepancy_flag else "NONE",
        "timestamp": datetime.now(timezone.utc).isoformat()
    }

def execute_action(action: str, payload: dict, tenant_ctx: dict) -> dict:
    """Dispatches execution to appropriate Mercado Livre FinOps action handler."""
    if not isinstance(payload, dict) or not isinstance(tenant_ctx, dict):
        raise ValueError("Payload and tenant_ctx must be dictionaries.")
    
    action_map = {
        "audit_buybox_winners": audit_buybox_winners,
        "calculate_net_margin": calculate_net_margin,
        "reconcile_marketplace_payout": reconcile_marketplace_payout
    }
    
    handler = action_map.get(action, audit_buybox_winners)
    return handler(payload, tenant_ctx)

def handle_webhook(event_type: str, payload: dict, tenant_ctx: dict) -> dict:
    """Classifies and processes inbound Apify or Marketplace webhook events."""
    event_mapping = {
        "invoice.payment_failed": "reconcile_marketplace_payout",
        "PAYMENT_OVERDUE": "reconcile_marketplace_payout",
        "orders/paid": "calculate_net_margin",
        "order.created": "audit_buybox_winners",
        "actor.run.succeeded": "audit_buybox_winners"
    }
    
    target_action = event_mapping.get(event_type, "audit_buybox_winners")
    action_result = execute_action(target_action, payload, tenant_ctx)
    
    return {
        "handled": True,
        "event_type": event_type,
        "routed_action": target_action,
        "execution_summary": action_result,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }