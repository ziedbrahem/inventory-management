"""
Tests for restocking API endpoints.
"""
from datetime import datetime, timedelta

import pytest

import main


@pytest.fixture(autouse=True)
def clear_restock_orders():
    """Submitted orders are held in a module-level list; isolate each test."""
    main.restock_orders.clear()
    yield
    main.restock_orders.clear()


class TestRestockRecommendations:
    """Test suite for GET /api/restocking/recommendations."""

    def test_get_recommendations_without_budget(self, client):
        """Test that omitting the budget returns every item's full need."""
        response = client.get("/api/restocking/recommendations")
        assert response.status_code == 200

        data = response.json()
        for field in ["budget", "lines", "total_cost", "remaining_budget", "max_budget"]:
            assert field in data
        assert len(data["lines"]) > 0
        assert abs(data["total_cost"] - data["max_budget"]) < 0.01
        for line in data["lines"]:
            assert line["quantity"] == line["needed"]

    def test_recommendation_line_structure(self, client):
        """Test that each line has the expected fields and types."""
        data = client.get("/api/restocking/recommendations").json()
        for line in data["lines"]:
            assert isinstance(line["sku"], str)
            assert isinstance(line["name"], str)
            assert line["trend"] in ["increasing", "stable", "decreasing"]
            assert isinstance(line["quantity"], int) and line["quantity"] > 0
            assert isinstance(line["lead_time_days"], int) and line["lead_time_days"] > 0
            assert abs(line["line_total"] - line["quantity"] * line["unit_cost"]) < 0.01

    def test_max_budget_calculation(self, client):
        """Test that max_budget equals the cost of every recommended item's full need."""
        data = client.get("/api/restocking/recommendations").json()
        expected = sum(l["needed"] * l["unit_cost"] for l in data["lines"])
        assert abs(data["max_budget"] - expected) < 0.01

    def test_recommendations_exclude_fully_stocked_items(self, client):
        """Test that SKUs whose stock covers the forecast are not recommended."""
        # PSU-501 has 420 on hand against a forecast of 252.
        data = client.get("/api/restocking/recommendations").json()
        assert "PSU-501" not in [l["sku"] for l in data["lines"]]

    def test_recommendations_ranked_by_trend(self, client):
        """Test that increasing-trend items come before stable, then decreasing."""
        data = client.get("/api/restocking/recommendations").json()
        rank = {"increasing": 0, "stable": 1, "decreasing": 2}
        ranks = [rank[l["trend"]] for l in data["lines"]]
        assert ranks == sorted(ranks)

    def test_recommendations_stay_within_budget(self, client):
        """Test that the total cost never exceeds the budget."""
        for budget in [500, 5000, 20000, 50000]:
            data = client.get(f"/api/restocking/recommendations?budget={budget}").json()
            assert data["budget"] == budget
            assert data["total_cost"] <= budget + 0.01
            assert abs(data["remaining_budget"] - (budget - data["total_cost"])) < 0.01

    def test_recommendations_partial_last_line(self, client):
        """Test that a budget short of the full need yields a partially filled line."""
        data = client.get("/api/restocking/recommendations?budget=20000").json()
        partial = [l for l in data["lines"] if l["quantity"] < l["needed"]]
        assert len(partial) >= 1

    def test_recommendations_zero_budget(self, client):
        """Test that a zero budget returns no lines."""
        data = client.get("/api/restocking/recommendations?budget=0").json()
        assert data["lines"] == []
        assert data["total_cost"] == 0

    def test_recommendations_negative_budget(self, client):
        """Test that a negative budget is rejected."""
        response = client.get("/api/restocking/recommendations?budget=-1")
        assert response.status_code == 400
        assert "detail" in response.json()

    @pytest.mark.parametrize("budget", ["nan", "inf", "-inf"])
    def test_recommendations_non_finite_budget(self, client, budget):
        """Test that nan/inf budgets are rejected instead of crashing."""
        response = client.get(f"/api/restocking/recommendations?budget={budget}")
        assert response.status_code == 400


class TestRestockOrders:
    """Test suite for the restocking orders endpoints."""

    def test_get_restock_orders_empty(self, client):
        """Test that no orders exist before any are submitted."""
        response = client.get("/api/restocking/orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_restock_order(self, client):
        """Test submitting an order computes totals and lead time server-side."""
        payload = {"lines": [{"sku": "GSK-203", "quantity": 10}, {"sku": "MTR-304", "quantity": 2}]}
        response = client.post("/api/restocking/orders", json=payload)
        assert response.status_code == 201

        order = response.json()
        assert order["status"] == "Submitted"
        assert order["order_number"].startswith("RST-")
        # 10 x 6.25 + 2 x 450.00
        assert abs(order["total_cost"] - 962.5) < 0.01
        # Lead time is the slowest line: MTR-304 at 21 days.
        assert order["lead_time_days"] == 21

        created = datetime.fromisoformat(order["created_date"])
        expected = datetime.fromisoformat(order["expected_delivery"])
        assert expected - created == timedelta(days=21)

    def test_created_order_is_listed(self, client):
        """Test that submitted orders are returned newest first."""
        client.post("/api/restocking/orders", json={"lines": [{"sku": "GSK-203", "quantity": 1}]})
        client.post("/api/restocking/orders", json={"lines": [{"sku": "WDG-001", "quantity": 1}]})

        data = client.get("/api/restocking/orders").json()
        assert len(data) == 2
        assert data[0]["lines"][0]["sku"] == "WDG-001"
        assert data[0]["order_number"] != data[1]["order_number"]

    def test_create_order_unknown_sku(self, client):
        """Test that an unknown SKU is rejected."""
        response = client.post("/api/restocking/orders", json={"lines": [{"sku": "NOPE-999", "quantity": 1}]})
        assert response.status_code == 400
        assert "unknown sku" in response.json()["detail"].lower()

    def test_create_order_zero_quantity(self, client):
        """Test that a non-positive quantity is rejected."""
        response = client.post("/api/restocking/orders", json={"lines": [{"sku": "GSK-203", "quantity": 0}]})
        assert response.status_code == 400

    def test_create_order_duplicate_sku(self, client):
        """Test that the same SKU twice in one order is rejected."""
        payload = {"lines": [{"sku": "GSK-203", "quantity": 1}, {"sku": "GSK-203", "quantity": 2}]}
        response = client.post("/api/restocking/orders", json=payload)
        assert response.status_code == 400

    def test_create_order_empty_lines(self, client):
        """Test that an order with no lines fails validation."""
        response = client.post("/api/restocking/orders", json={"lines": []})
        assert response.status_code == 422

    def test_create_order_exceeding_need(self, client):
        """Test that ordering more than the outstanding need is rejected."""
        response = client.post("/api/restocking/orders", json={"lines": [{"sku": "GSK-203", "quantity": 999999}]})
        assert response.status_code == 400
        assert "exceeds" in response.json()["detail"].lower()

    def test_create_order_fully_stocked_sku(self, client):
        """Test that a SKU with no outstanding need cannot be ordered."""
        # PSU-501 stock (420) already covers its forecast (252).
        response = client.post("/api/restocking/orders", json={"lines": [{"sku": "PSU-501", "quantity": 1}]})
        assert response.status_code == 400

    def test_submitted_order_reduces_need(self, client):
        """Test that placed quantities are subtracted from later recommendations."""
        before = {l["sku"]: l["needed"] for l in client.get("/api/restocking/recommendations").json()["lines"]}
        client.post("/api/restocking/orders", json={"lines": [{"sku": "GSK-203", "quantity": 100}]})
        after = {l["sku"]: l["needed"] for l in client.get("/api/restocking/recommendations").json()["lines"]}
        assert after["GSK-203"] == before["GSK-203"] - 100

    def test_fully_ordered_sku_drops_out(self, client):
        """Test that a SKU ordered in full is no longer recommended or orderable."""
        need = {l["sku"]: l["needed"] for l in client.get("/api/restocking/recommendations").json()["lines"]}["GSK-203"]
        client.post("/api/restocking/orders", json={"lines": [{"sku": "GSK-203", "quantity": need}]})
        skus = [l["sku"] for l in client.get("/api/restocking/recommendations").json()["lines"]]
        assert "GSK-203" not in skus
        response = client.post("/api/restocking/orders", json={"lines": [{"sku": "GSK-203", "quantity": 1}]})
        assert response.status_code == 400

    def test_failed_order_is_not_stored(self, client):
        """Test that a rejected order leaves the order list unchanged."""
        client.post("/api/restocking/orders", json={"lines": [{"sku": "NOPE-999", "quantity": 1}]})
        assert client.get("/api/restocking/orders").json() == []
