import pytest
from handler import (
    execute_action,
    handle_webhook,
    audit_buybox_winners,
    calculate_net_margin,
    reconcile_marketplace_payout,
    _validate_cnpj,
    DEFAULT_PAYLOAD
)

def test_default_payload_audit_buybox_winners():
    """Test 1: Default sample payload on primary action audit_buybox_winners."""
    payload = DEFAULT_PAYLOAD.copy()
    tenant_ctx = {"access_token": "mock-token-123"}
    
    result = execute_action("audit_buybox_winners", payload, tenant_ctx)
    
    assert isinstance(result, dict)
    assert result["action"] == "audit_buybox_winners"
    assert result["seller_id"] == "ML_BR_9928173"
    assert result["audited_skus_count"] == 2
    assert isinstance(result["total_estimated_monthly_leakage_brl"], float)
    assert isinstance(result["leakage_threshold_exceeded"], bool)
    assert result["api_sync_ready"] is True
    assert "timestamp" in result
    
    results = result["results"]
    assert len(results) == 2
    for item in results:
        assert "sku" in item
        assert "seller_price" in item
        assert "buybox_winner_price" in item
        assert "price_delta_pct" in item
        assert "has_buybox" in item
        assert "estimated_monthly_leakage_brl" in item

def test_secondary_actions_edge_cases():
    """Test 2: Secondary actions with realistic B2B edge-case values."""
    payload = {
        "seller_id": "ML_BR_1111111",
        "target_skus": ["SKU-ALPHA-1", "SKU-BETA-2", "SKU-GAMMA-3"],
        "include_fulfillment_fees": False,
        "alert_threshold_pct": 5.0
    }
    tenant_ctx = {} # No access token

    # Test calculate_net_margin
    margin_result = execute_action("calculate_net_margin", payload, tenant_ctx)
    assert margin_result["action"] == "calculate_net_margin"
    assert margin_result["aggregate_gross_revenue_brl"] > 0
    assert margin_result["aggregate_net_margin_brl"] > 0
    assert len(margin_result["waterfall_breakdown"]) == 3
    for item in margin_result["waterfall_breakdown"]:
        assert item["fulfillment_fee_brl"] == 0.0

    # Test reconcile_marketplace_payout
    payout_result = execute_action("reconcile_marketplace_payout", payload, tenant_ctx)
    assert payout_result["action"] == "reconcile_marketplace_payout"
    assert payout_result["seller_id"] == "ML_BR_1111111"
    assert payout_result["reconciliation_status"] in ["DISCREPANCY_DETECTED", "RECONCILED"]
    assert "variance_brl" in payout_result
    assert payout_result["api_sync_ready"] is False if "api_sync_ready" in payout_result else True

def test_handle_webhook_apify_event():
    """Test 3: handle_webhook with a realistic apify webhook event payload."""
    event_type = "actor.run.succeeded"
    payload = {
        "seller_id": "ML_BR_8888888",
        "target_skus": ["SKU-WEBHOOK-TST"]
    }
    tenant_ctx = {"access_token": "webhook-token-xyz"}

    response = handle_webhook(event_type, payload, tenant_ctx)

    assert isinstance(response, dict)
    assert response["handled"] is True
    assert response["event_type"] == event_type
    assert response["routed_action"] == "audit_buybox_winners"
    assert "timestamp" in response
    
    exec_summary = response["execution_summary"]
    assert exec_summary["action"] == "audit_buybox_winners"
    assert exec_summary["seller_id"] == "ML_BR_8888888"
    assert exec_summary["audited_skus_count"] == 1
    assert exec_summary["api_sync_ready"] is True

def test_boundary_zero_invalid_values_resilience():
    """Test 4: Boundary, zero, and invalid value resilience."""
    # Test invalid inputs to execute_action triggering ValueError
    with pytest.raises(ValueError):
        execute_action("audit_buybox_winners", "not-a-dict", {}) # type: ignore

    with pytest.raises(ValueError):
        execute_action("audit_buybox_winners", {}, "not-a-dict") # type: ignore

    # Test empty payloads and extreme boundary values
    empty_payload = {
        "seller_id": "",
        "target_skus": [],
        "max_competitor_price_diff": 0.0,
        "alert_threshold_pct": 0.0
    }
    tenant_ctx = {}

    margin_res = calculate_net_margin(empty_payload, tenant_ctx)
    assert margin_res["aggregate_gross_revenue_brl"] == 0.0
    assert margin_res["aggregate_net_margin_brl"] == 0.0
    assert margin_res["aggregate_net_margin_pct"] == 0.0

    payout_res = reconcile_marketplace_payout(empty_payload, tenant_ctx)
    assert payout_res["reconciliation_status"] == "DISCREPANCY_DETECTED"

    # Test helper internal validation logic (_validate_cnpj)
    # Valid and invalid CNPJs (e.g. 00.000.000/0001-91 is invalid, valid formats checked via helper)
    assert _validate_cnpj("00.000.000/0000-00") is False
    assert _validate_cnpj("11.111.111/1111-11") is False
    assert _validate_cnpj("abc") is False