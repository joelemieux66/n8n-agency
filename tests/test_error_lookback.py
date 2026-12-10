"""Error reporting window: 90d and all-time ranges (CE error-prefs parity)."""

from backend.modules.errors import collector


async def test_all_and_90d_ranges_count_old_errors(test_db):
    db = await collector.get_db()
    for when in ("agd_now('-2 days')", "agd_now('-60 days')", "agd_now('-200 days')"):
        await db.execute(
            "INSERT INTO errors (workflow_id, workflow_name, execution_id, node_name, error_message, error_type, "
            f"occurred_at, instance_id) VALUES ('w', 'W', '', '', 'boom', 'Error', {when}, 'i1')"
        )
    await db.commit()
    assert await collector.get_error_count_range("24h") == 0
    assert await collector.get_error_count_range("7d") == 1
    assert await collector.get_error_count_range("90d") == 2
    assert await collector.get_error_count_range("all") == 3
    assert await collector.get_error_count_range("all", ["i1"]) == 3
    assert await collector.get_error_count_range("all", []) == 0
    assert len(await collector.get_errors(50, 0, "", "all")) == 3


async def test_errors_route_reports_count_range_for_all(client):
    body = (await client.get("/api/errors?instance_id=all&range=all")).json()
    assert body["range"] == "all" and "count_range" in body
