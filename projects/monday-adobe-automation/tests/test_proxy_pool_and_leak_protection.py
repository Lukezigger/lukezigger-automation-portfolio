#!/usr/bin/env python3
"""
Unit test for 200-IP Quota System, Disjoint Worker Split, and Leak Protection.
"""

import os
import sys
import tempfile
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

TEST_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TEST_DIR))

from src.workflow.worker_engine_v2 import ProxyManager, WorkerEngineV2
from src.workflow.task_coordinator_v2 import TaskCoordinatorV2


def test_proxy_manager_and_quota():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_path = tmp_path / "test_coordinator.db"

        # Create dummy proxy files for Worker 1 and Worker 2
        w1_file = tmp_path / "proxies_worker_1.txt"
        w2_file = tmp_path / "proxies_worker_2.txt"

        w1_proxies = [f"http://user:pass@192.168.1.{i}:8080" for i in range(1, 4)]
        w2_proxies = [f"http://user:pass@192.168.2.{i}:8080" for i in range(1, 4)]

        w1_file.write_text("\n".join(w1_proxies), encoding="utf-8")
        w2_file.write_text("\n".join(w2_proxies), encoding="utf-8")

        # Initialize ProxyManager for worker_1
        pm_w1 = ProxyManager(worker_id="worker_1", db_path=db_path, proxy_file_path=w1_file)
        # Initialize ProxyManager for worker_2
        pm_w2 = ProxyManager(worker_id="worker_2", db_path=db_path, proxy_file_path=w2_file)

        # 1. Verify Slot IDs
        conn = sqlite3.connect(str(db_path))
        c = conn.cursor()
        c.execute("SELECT slot_id, worker_id, proxy_url, login_count, status FROM ip_quota ORDER BY slot_id ASC")
        rows = c.fetchall()
        assert len(rows) == 6, f"Expected 6 proxies in DB, got {len(rows)}"
        assert rows[0][0] == "IP-001" and rows[0][1] == "worker_1"
        assert rows[1][0] == "IP-002" and rows[1][1] == "worker_1"
        assert rows[2][0] == "IP-003" and rows[2][1] == "worker_1"
        assert rows[3][0] == "IP-101" and rows[3][1] == "worker_2"
        assert rows[4][0] == "IP-102" and rows[4][1] == "worker_2"
        assert rows[5][0] == "IP-103" and rows[5][1] == "worker_2"

        # 2. Test Round-Robin Selection for worker_1
        p1 = pm_w1.get_eligible_proxy()
        assert p1["slot_id"] == "IP-001"
        pm_w1.record_login(p1["proxy_url"], "1.1.1.1")

        p2 = pm_w1.get_eligible_proxy()
        assert p2["slot_id"] == "IP-002", f"Expected IP-002 next in round-robin, got {p2['slot_id']}"
        pm_w1.record_login(p2["proxy_url"], "1.1.1.2")

        p3 = pm_w1.get_eligible_proxy()
        assert p3["slot_id"] == "IP-003"
        pm_w1.record_login(p3["proxy_url"], "1.1.1.3")

        # Now all 3 have login_count = 1; round-robin should return IP-001 based on oldest last_used_at
        p1_again = pm_w1.get_eligible_proxy()
        assert p1_again["slot_id"] == "IP-001"

        # 3. Test 50-Login Hard Cap
        c.execute("UPDATE ip_quota SET login_count = 49 WHERE slot_id = 'IP-001'")
        conn.commit()
        pm_w1.record_login(p1["proxy_url"], "1.1.1.1")
        c.execute("SELECT login_count, status FROM ip_quota WHERE slot_id = 'IP-001'")
        st = c.fetchone()
        assert st[0] == 50, f"Expected 50 logins, got {st[0]}"
        assert st[1] == "EXHAUSTED_50", f"Expected status EXHAUSTED_50, got {st[1]}"

        # IP-001 must no longer be returned as eligible
        p_next = pm_w1.get_eligible_proxy()
        assert p_next["slot_id"] != "IP-001", "Exhausted proxy must not be returned!"

        # 4. Test Cooldown Status
        pm_w1.mark_cooldown(p2["proxy_url"], minutes=60)
        c.execute("SELECT status FROM ip_quota WHERE slot_id = 'IP-002'")
        assert c.fetchone()[0] == "COOLDOWN"

        # 5. Test Failed Proxy Status
        pm_w1.mark_failed(p3["proxy_url"], "Connection refused")
        c.execute("SELECT status FROM ip_quota WHERE slot_id = 'IP-003'")
        assert c.fetchone()[0] == "FAILED_PROXY"

        conn.close()
        print("ALL PROXY MANAGER & QUOTA TESTS PASSED!")


def test_worker_ports_and_config():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        coord = TaskCoordinatorV2(root_dir=tmp_path, db_name="test.db")
        w1 = WorkerEngineV2(worker_id="worker_1", coordinator=coord, headless=True)
        w2 = WorkerEngineV2(worker_id="worker_2", coordinator=coord, headless=True)

        assert w1.adobe_port == 9241, f"Expected 9241 for w1, got {w1.adobe_port}"
        assert w1.local_proxy_port == 19241, f"Expected 19241 for w1, got {w1.local_proxy_port}"

        assert w2.adobe_port == 9242, f"Expected 9242 for w2, got {w2.adobe_port}"
        assert w2.local_proxy_port == 19242, f"Expected 19242 for w2, got {w2.local_proxy_port}"

        print("ALL WORKER PORT AND ISOLATION TESTS PASSED!")


class MockPage:
    def __init__(self, ip_to_return: str, should_fail: bool = False):
        self.ip_to_return = ip_to_return
        self.should_fail = should_fail

    def goto(self, url, timeout=15000, wait_until="domcontentloaded"):
        if self.should_fail:
            raise RuntimeError("Connection timeout")

    def locator(self, sel):
        class MockLocator:
            def __init__(self, text):
                self._text = text
            def inner_text(self, timeout=5000):
                return self._text
        return MockLocator(f'{{"ip": "{self.ip_to_return}"}}')


def test_leak_protection_scenarios():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        coord = TaskCoordinatorV2(root_dir=tmp_path, db_name="test.db")
        w1 = WorkerEngineV2(worker_id="worker_1", coordinator=coord, headless=True)
        w1.proxy_manager.host_ip = "203.0.113.10"

        # Case 1: Direct mode fallback (no proxy configured)
        page_direct = MockPage("203.0.113.10")
        exit_ip = w1.verify_exit_ip(page_direct, active_proxy_info=None)
        assert exit_ip == "203.0.113.10", "Direct mode must return host IP without error"

        # Case 2: Proxy configured, valid distinct exit IP (No leak)
        proxy_info = {"slot_id": "IP-001", "proxy_url": "http://user:pass@192.168.1.1:8080"}
        conn = sqlite3.connect(str(w1.proxy_manager.db_path))
        conn.execute("INSERT OR REPLACE INTO ip_quota (slot_id, proxy_url, worker_id, month_key, status) VALUES (?, ?, 'worker_1', '2026-11', 'ACTIVE')", (proxy_info["slot_id"], proxy_info["proxy_url"]))
        conn.commit()
        conn.close()
        page_good = MockPage("198.51.100.5")
        exit_ip = w1.verify_exit_ip(page_good, active_proxy_info=proxy_info)
        assert exit_ip == "198.51.100.5", f"Expected exit IP 198.51.100.5, got {exit_ip}"

        # Case 3: Proxy configured, but exit IP matches host IP -> LEAK DETECTED!
        page_leak = MockPage("203.0.113.10")
        leak_triggered = False
        try:
            w1.verify_exit_ip(page_leak, active_proxy_info=proxy_info)
        except RuntimeError as e:
            if "LEAK_PROTECTION_TRIGGERED" in str(e):
                leak_triggered = True
        assert leak_triggered, "Expected leak protection to trigger and abort session!"

        # Verify proxy was marked FAILED_PROXY in DB
        conn = sqlite3.connect(str(w1.proxy_manager.db_path))
        c = conn.cursor()
        c.execute("SELECT status FROM ip_quota WHERE proxy_url = ?", (proxy_info["proxy_url"],))
        st = c.fetchone()
        assert st and st[0] == "FAILED_PROXY", f"Proxy should be FAILED_PROXY, got {st}"
        conn.close()

        print("ALL ANTI-LEAK INTEGRITY AND DETECTION TESTS PASSED!")


if __name__ == "__main__":
    test_proxy_manager_and_quota()
    test_worker_ports_and_config()
    test_leak_protection_scenarios()
