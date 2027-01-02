"""End-to-end FastAPI REST API and SQLite persistence tests using `TestClient`."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from airlock.api.server import create_app


def test_api_crud_lifecycle_ui_and_db_persistence(tmp_path: Path) -> None:
    db_file = tmp_path / "api_e2e.db"

    app1 = create_app(
        db_path=db_file,
        dry_run_proxy=True,
        dev_mode_override=True,
    )
    with TestClient(app1) as client:
        # 1. Health & Decoupled Dashboard UI
        assert client.get("/api/health").json()["status"] == "ok"
        ui_res = client.get("/")
        assert ui_res.status_code == 200
        assert "AIRLOCK" in ui_res.text
        assert client.get("/ui/app.js").status_code == 200

        # 2. Create Website Blocklist & App Whitelist
        web_list = client.post(
            "/api/lists",
            json={
                "name": "Social Distractions",
                "mode": "blocklist",
                "target_type": "website",
                "items": ["https://www.YouTube.com/watch?v=1", "*.reddit.com"],
            },
        )
        assert web_list.status_code == 201
        web_list_data = web_list.json()
        assert web_list_data["items"] == ["www.youtube.com", "reddit.com"]

        app_list = client.post(
            "/api/lists",
            json={
                "name": "Coding Tools",
                "mode": "whitelist",
                "target_type": "app",
                "items": ["Code", r"C:\Program Files\Obsidian\Obsidian.EXE"],
            },
        )
        assert app_list.status_code == 201
        assert app_list.json()["items"] == ["code.exe", "obsidian.exe"]

        # Duplicate name -> 409 Conflict; Invalid domain -> 422
        dup = client.post(
            "/api/lists",
            json={
                "name": "Social Distractions",
                "mode": "blocklist",
                "target_type": "website",
                "items": ["x.com"],
            },
        )
        assert dup.status_code == 409

        bad_dom = client.post(
            "/api/lists",
            json={
                "name": "Bad List",
                "mode": "blocklist",
                "target_type": "website",
                "items": ["not a valid domain"],
            },
        )
        assert bad_dom.status_code == 422

        # 3. Create Weekly Schedule & Scheduled Break
        sched = client.post(
            "/api/schedules",
            json={
                "task_name": "Night Wind-Down",
                "days_of_week": [0, 1, 2, 3, 4],
                "start_time": "23:00",
                "end_time": "02:00",
                "list_id": web_list_data["id"],
            },
        )
        assert sched.status_code == 201
        assert sched.json()["is_break"] is False

        brk = client.post(
            "/api/schedules",
            json={
                "task_name": "Midday Walk",
                "day_of_week": 2,
                "start_time": "12:00",
                "end_time": "13:00",
                "is_break": True,
            },
        )
        assert brk.status_code == 201
        assert brk.json()["is_break"] is True
        assert brk.json()["list_ids"] == []

        # 4. Start Quick Block & inspect Live Status
        qb = client.post(
            "/api/quick-blocks",
            json={
                "task_name": "25m Sprint",
                "duration_minutes": 25,
                "list_ids": [web_list_data["id"], app_list.json()["id"]],
            },
        )
        assert qb.status_code == 201

        st = client.get("/api/status").json()
        assert st["dev_mode"] is True
        assert st["blocking_active"] is True
        assert st["web_blocking_active"] is True
        assert st["app_blocking_active"] is True
        assert st["proxy_enabled"] is True
        assert "25m Sprint" in st["current_tasks"]
        assert len(st["active_rules"]) >= 2

        # 5. Running Apps Scanner & Blocked Logs endpoints
        running_resp = client.get("/api/system/running-apps")
        assert running_resp.status_code == 200
        assert isinstance(running_resp.json(), list)

        logs_resp = client.get("/api/logs/blocked")
        assert logs_resp.status_code == 200
        assert logs_resp.json() == []

    # 6. Verify SQLite Persistence across full application restart + Strict Lock (DEV_MODE=False)
    app2 = create_app(
        db_path=db_file,
        dry_run_proxy=True,
        dev_mode_override=False,
    )
    with TestClient(app2) as client2:
        persisted_lists = client2.get("/api/lists").json()
        assert len(persisted_lists) == 2

        persisted_schedules = client2.get("/api/schedules").json()
        assert len(persisted_schedules) == 2

        st2 = client2.get("/api/status").json()
        assert st2["blocking_active"] is True
        assert st2["is_locked"] is True
        active_qb_id = st2["active_quick_blocks"][0]["id"]

        # Attempt to stop active quick block or trigger Dev Override in strict mode -> 403 Forbidden!
        stop_attempt = client2.delete(f"/api/quick-blocks/{active_qb_id}")
        assert stop_attempt.status_code == 403

        override_attempt = client2.post("/api/dev/override-stop")
        assert override_attempt.status_code == 403

        # Attempt to delete active rule list -> 403 Forbidden!
        del_attempt = client2.delete(f"/api/lists/{persisted_lists[0]['id']}")
        assert del_attempt.status_code == 403
