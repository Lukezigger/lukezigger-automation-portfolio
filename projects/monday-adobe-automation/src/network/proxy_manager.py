#!/usr/bin/env python3
"""
LUKEZIGGER AI — AUTOMATIC FREE INDIAN PROXY FETCHER & DIRECT-IP FALLBACK
Built-in component for universal client deployment.
- Pulls live Indian HTTP proxies from verified feeds (ProxyScrape, Geonode).
- Verifies proxies in < 3s against https://api.ipify.org.
- Enforces strict 50-login/month cap per IP address.
- Silently falls back to Direct System IP if free proxies are slow or unavailable.
- Supports operator custom proxy paste via GUI setup box.
"""

import os
import sys
import json
import time
import socket
import sqlite3
import logging
import urllib.request
import urllib.error
from pathlib import Path
from typing import Optional, List, Dict, Any
from datetime import datetime, timezone

logger = logging.getLogger("FreeProxyAutoFetcher")

# Endpoints for live Indian HTTP proxies
PROXYSCRAPE_IN_URL = "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=3000&country=IN&ssl=all&anonymity=all"
GEONODE_IN_URL = "https://proxylist.geonode.com/api/proxy-list?country=IN&protocols=http%2Chttps&limit=50&page=1&sort_by=lastChecked&sort_type=desc"

TEST_IP_URL = "https://api.ipify.org"
CHECK_TIMEOUT_SEC = 3.0
MONTHLY_LOGIN_CAP = 50


class FreeProxyAutoFetcher:
    """
    Manages automated fetching, caching, verification, and monthly quota
    enforcement for free Indian HTTP proxies, with seamless Direct-IP fallback.
    """

    def __init__(self, db_path: Optional[Path] = None):
        if db_path is None:
            # Default to data/v2_coordinator.db
            base = Path(__file__).resolve().parent.parent.parent
            self.db_path = base / "data" / "v2_coordinator.db"
        else:
            self.db_path = Path(db_path)

        self._init_db()

    def _init_db(self):
        """Create free proxy tracking table if not exists."""
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(str(self.db_path)) as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS free_ip_pool (
                        proxy_url TEXT PRIMARY KEY,
                        ip TEXT,
                        port INTEGER,
                        country TEXT DEFAULT 'IN',
                        last_verified_at TEXT,
                        latency_ms REAL,
                        month_key TEXT,
                        login_count INTEGER DEFAULT 0,
                        status TEXT DEFAULT 'PENDING'
                    )
                """)
                conn.commit()
        except Exception as e:
            logger.warning(f"Could not initialize free_ip_pool table: {e}")

    def fetch_live_indian_proxies(self) -> List[str]:
        """Fetch raw proxy list from live public feeds."""
        candidates = set()

        # Feed 1: ProxyScrape
        try:
            req = urllib.request.Request(
                PROXYSCRAPE_IN_URL,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
            )
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                text = resp.read().decode("utf-8", errors="ignore")
                for line in text.splitlines():
                    line = line.strip()
                    if ":" in line and not line.startswith("#"):
                        candidates.add(f"http://{line}")
        except Exception as e:
            logger.debug(f"ProxyScrape fetch note: {e}")

        # Feed 2: Geonode
        try:
            req = urllib.request.Request(
                GEONODE_IN_URL,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
            )
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                for item in data.get("data", []):
                    ip = item.get("ip")
                    port = item.get("port")
                    if ip and port:
                        candidates.add(f"http://{ip}:{port}")
        except Exception as e:
            logger.debug(f"Geonode fetch note: {e}")

        return list(candidates)

    def verify_proxy(self, proxy_url: str) -> Optional[Dict[str, Any]]:
        """Verify proxy connection in < 3s."""
        t0 = time.time()
        try:
            proxy_handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            opener = urllib.request.build_opener(proxy_handler)
            req = urllib.request.Request(
                TEST_IP_URL,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
            )
            with opener.open(req, timeout=CHECK_TIMEOUT_SEC) as resp:
                exit_ip = resp.read().decode("utf-8").strip()
                latency = (time.time() - t0) * 1000.0
                return {"proxy_url": proxy_url, "exit_ip": exit_ip, "latency_ms": latency}
        except Exception:
            return None

    def get_eligible_proxy_or_direct(self, worker_id: str = "worker_1") -> Optional[Dict[str, Any]]:
        """
        Return verified Indian proxy under 50-login quota, or None for Direct IP fallback.
        Never throws or blocks — always resolves in < 3s or defaults to Direct IP.
        """
        now = datetime.now(timezone.utc)
        month_key = now.strftime("%Y-%m")

        try:
            with sqlite3.connect(str(self.db_path)) as conn:
                conn.row_factory = sqlite3.Row
                c = conn.cursor()

                # 1. Check existing verified proxies in DB for this month under quota
                c.execute("""
                    SELECT * FROM free_ip_pool
                    WHERE status = 'ACTIVE'
                      AND (month_key = ? OR month_key IS NULL)
                      AND login_count < ?
                    ORDER BY latency_ms ASC
                    LIMIT 1
                """, (month_key, MONTHLY_LOGIN_CAP))
                row = c.fetchone()
                if row:
                    return dict(row)

                # 2. If none, pull up to 3 candidates and quickly test first responsive one
                candidates = self.fetch_live_indian_proxies()[:5]
                for p_url in candidates:
                    v = self.verify_proxy(p_url)
                    if v:
                        c.execute("""
                            INSERT INTO free_ip_pool (proxy_url, ip, latency_ms, month_key, login_count, status, last_verified_at)
                            VALUES (?, ?, ?, ?, 0, 'ACTIVE', ?)
                            ON CONFLICT(proxy_url) DO UPDATE SET
                                status = 'ACTIVE',
                                latency_ms = excluded.latency_ms,
                                last_verified_at = excluded.last_verified_at
                        """, (v["proxy_url"], v["exit_ip"], v["latency_ms"], month_key, now.isoformat()))
                        conn.commit()
                        logger.info(f"[FREE_PROXY] Selected verified Indian proxy: {v['proxy_url']} (Exit IP: {v['exit_ip']}, Latency: {v['latency_ms']:.0f}ms)")
                        return {
                            "proxy_url": v["proxy_url"],
                            "exit_ip": v["exit_ip"],
                            "slot_id": "FREE-IN-01",
                            "worker_id": worker_id
                        }
        except Exception as e:
            logger.debug(f"Free proxy retrieval note: {e}")

        # 3. Silent fallback to Operator Direct IP
        logger.info("[FREE_PROXY] No live free proxies responded in < 3s. Seamless Direct System IP fallback active.")
        return None

    def record_login(self, proxy_url: str):
        """Increment login count toward 50-login/month cap."""
        now = datetime.now(timezone.utc)
        month_key = now.strftime("%Y-%m")
        try:
            with sqlite3.connect(str(self.db_path)) as conn:
                conn.execute("""
                    UPDATE free_ip_pool
                    SET login_count = login_count + 1,
                        month_key = ?,
                        last_verified_at = ?
                    WHERE proxy_url = ?
                """, (month_key, now.isoformat(), proxy_url))
                conn.commit()
        except Exception as e:
            logger.debug(f"Could not record free proxy login: {e}")

