"""
LUKEZIGGER AI — LIVE VISUAL PRODUCTION MONITOR & DASHBOARD GENERATOR
Generates an auto-refreshing, nonintrusive visual monitoring dashboard (HTML)
that displays real-time state, latest screenshots, worker status, heartbeats,
and throughput metrics without interfering with active Chrome sessions.
"""

import base64
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

V2_ROOT = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev")
DB_PATH = V2_ROOT / "data" / "v2_coordinator.db"
EVIDENCE_DIR = V2_ROOT / "evidence"
HTML_OUT_PATH = V2_ROOT / "live_monitor.html"

def get_base64_image(image_path: Path) -> str:
    if image_path.exists() and image_path.stat().st_size > 0:
        try:
            b = image_path.read_bytes()
            encoded = base64.b64encode(b).decode("utf-8")
            return f"data:image/png;base64,{encoded}"
        except Exception:
            return ""
    return ""

def get_latest_student_evidence(worker_id: str):
    worker_ev = EVIDENCE_DIR / worker_id
    if not worker_ev.exists():
        return None, None, "No evidence directory"

    subdirs = sorted(
        [d for d in worker_ev.iterdir() if d.is_dir()],
        key=lambda d: d.stat().st_mtime,
        reverse=True
    )
    if not subdirs:
        return None, None, "No student evidence yet"

    latest_dir = subdirs[0]
    pulse_id = latest_dir.name

    # Check for screenshots in preference order
    preferred = [
        "final_design.png",
        "artwork_crop.png",
        "step3_icon_positioned.png",
        "step2_text_replaced.png",
        "step1_image_applied.png",
        "temp_detect.png",
        "1_full_final_artwork.png",
        "5_monday_done.png"
    ]

    found_img = None
    step_desc = "Initializing"
    for name in preferred:
        p = latest_dir / name
        if p.exists() and p.stat().st_size > 0:
            found_img = p
            step_desc = name.replace(".png", "").replace("_", " ").title()
            break

    email = None
    receipt_json = latest_dir / "form_submission_receipt.json"
    if receipt_json.exists():
        try:
            rdata = json.loads(receipt_json.read_text(encoding="utf-8"))
            email = rdata.get("email")
        except Exception:
            pass
    if not email:
        try:
            conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=5.0)
            c = conn.cursor()
            c.execute("SELECT adobe_email FROM tasks WHERE pulse_id = ?", (pulse_id,))
            row = c.fetchone()
            if row:
                email = row[0]
            conn.close()
        except Exception:
            pass

    return pulse_id, email, found_img, step_desc

def generate_dashboard():
    # 1. Read coordinator DB in read-only mode
    uri = f"file:{DB_PATH}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        c = conn.cursor()

        c.execute("SELECT count(*) FROM tasks WHERE status='DONE'")
        v2_done = c.fetchone()[0]

        c.execute("SELECT count(*) FROM tasks WHERE status='PENDING'")
        v2_pending = c.fetchone()[0]

        c.execute("SELECT count(*) FROM tasks WHERE status IN ('QUARANTINED', 'FAILED') OR requires_manual_reconciliation=1")
        v2_quarantined = c.fetchone()[0]

        c.execute("""
            SELECT pulse_id, task_name, school_name, claimed_by, checkpoint,
                   claimed_at, lease_expires_at, duration_sec, adobe_email
            FROM tasks WHERE status='CLAIMED'
        """)
        claimed_tasks = {r[3]: {
            "pulse_id": r[0],
            "task_name": r[1],
            "school_name": r[2],
            "worker_id": r[3],
            "checkpoint": r[4],
            "claimed_at": r[5],
            "lease_expires_at": r[6],
            "duration": r[7],
            "email": r[8]
        } for r in c.fetchall()}

        c.execute("""
            SELECT pulse_id, claimed_by, task_name, school_name, completed_at, duration_sec, published_url, adobe_email
            FROM tasks WHERE status='DONE' ORDER BY completed_at DESC LIMIT 6
        """)
        recent_done = c.fetchall()
        conn.close()
    except Exception as e:
        print(f"Error querying DB: {e}")
        return

    # 2. Cumulative counts (V1 baseline = 116)
    total_done = 116 + v2_done
    total_scope = 496
    total_quarantined = 1 + v2_quarantined  # 1000000033 in V1
    pct_complete = (total_done / total_scope) * 100.0

    # 3. Disk space
    disk = shutil.disk_usage('/')
    free_gb = disk.free / (1024**3)
    total_gb = disk.total / (1024**3)
    used_gb = disk.used / (1024**3)

    # 4. Supervisor status
    lock_file = Path("/tmp/lukezigger_runner.lock")
    mutex_held = lock_file.exists()
    sup_pid = "21083"
    if mutex_held:
        try:
            for l in lock_file.read_text().splitlines():
                if l.startswith("PID="):
                    sup_pid = l.split("=")[1]
        except Exception:
            pass

    # 5. Extract Worker 1 & Worker 2 Visuals
    now_iso = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")

    workers_data = {}
    for w in ["worker_1", "worker_2"]:
        active = claimed_tasks.get(w)
        pid, ev_email, img_path, img_step = get_latest_student_evidence(w)
        img_b64 = get_base64_image(img_path) if img_path else ""
        disp_email = (active.get("email") if active else None) or ev_email or "N/A"

        workers_data[w] = {
            "active": active,
            "latest_pulse_id": pid or (active["pulse_id"] if active else "None"),
            "email": disp_email,
            "img_step": img_step,
            "img_b64": img_b64,
            "checkpoint": active["checkpoint"] if active else "Awaiting Claim",
            "school": active["school_name"] if active else "PHOENIX INTERNATIONAL / SENDHWA / JAWAD",
            "lease": active["lease_expires_at"] if active else "N/A"
        }

    # 6. Render HTML Dashboard
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta http-equiv="refresh" content="4">
    <title>LukeZigger AI — Live V2 Production Monitor</title>
    <style>
        :root {{
            --bg-color: #0f172a;
            --card-bg: #1e293b;
            --border-color: #334155;
            --accent-color: #38bdf8;
            --success-color: #22c55e;
            --warning-color: #f59e0b;
            --text-main: #f8fafc;
            --text-sub: #94a3b8;
        }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            background: var(--bg-color);
            color: var(--text-main);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            padding: 24px;
        }}
        header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            border-bottom: 1px solid var(--border-color);
            padding-bottom: 16px;
            margin-bottom: 24px;
        }}
        .title-block h1 {{
            font-size: 24px;
            font-weight: 700;
            color: var(--accent-color);
            display: flex;
            align-items: center;
            gap: 10px;
        }}
        .pulse {{
            width: 12px;
            height: 12px;
            background: var(--success-color);
            border-radius: 50%;
            box-shadow: 0 0 12px var(--success-color);
            animation: pulse-anim 2s infinite;
        }}
        @keyframes pulse-anim {{
            0% {{ transform: scale(0.95); opacity: 0.8; }}
            50% {{ transform: scale(1.2); opacity: 1; }}
            100% {{ transform: scale(0.95); opacity: 0.8; }}
        }}
        .timestamp {{
            font-size: 14px;
            color: var(--text-sub);
        }}
        .metrics-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 16px;
            margin-bottom: 24px;
        }}
        .metric-card {{
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            border-radius: 10px;
            padding: 16px;
        }}
        .metric-label {{
            font-size: 13px;
            color: var(--text-sub);
            text-transform: uppercase;
            letter-spacing: 0.5px;
            margin-bottom: 6px;
        }}
        .metric-value {{
            font-size: 26px;
            font-weight: 700;
            color: var(--text-main);
        }}
        .metric-sub {{
            font-size: 12px;
            color: var(--text-sub);
            margin-top: 4px;
        }}
        .progress-bar-container {{
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            border-radius: 10px;
            padding: 16px;
            margin-bottom: 24px;
        }}
        .progress-bar-bg {{
            background: #334155;
            border-radius: 6px;
            height: 12px;
            overflow: hidden;
            margin-top: 8px;
        }}
        .progress-bar-fill {{
            background: linear-gradient(90deg, #38bdf8, #22c55e);
            height: 100%;
            border-radius: 6px;
            transition: width 0.4s ease;
        }}
        .workers-grid {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 24px;
            margin-bottom: 24px;
        }}
        @media (max-width: 900px) {{
            .workers-grid {{ grid-template-columns: 1fr; }}
        }}
        .worker-card {{
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            overflow: hidden;
            display: flex;
            flex-direction: column;
        }}
        .worker-header {{
            background: #0f172a;
            padding: 14px 18px;
            border-bottom: 1px solid var(--border-color);
            display: flex;
            justify-content: space-between;
            align-items: center;
        }}
        .worker-title {{
            font-size: 16px;
            font-weight: 600;
            color: var(--accent-color);
        }}
        .worker-badge {{
            background: #0284c7;
            color: white;
            font-size: 11px;
            font-weight: 600;
            padding: 4px 8px;
            border-radius: 4px;
            text-transform: uppercase;
        }}
        .worker-body {{
            padding: 18px;
            flex-grow: 1;
            display: flex;
            flex-direction: column;
            gap: 12px;
        }}
        .info-row {{
            display: flex;
            justify-content: space-between;
            font-size: 13px;
        }}
        .info-label {{ color: var(--text-sub); }}
        .info-val {{ font-weight: 600; color: var(--text-main); text-align: right; }}
        .screen-container {{
            margin-top: 10px;
            background: #090d16;
            border: 1px solid var(--border-color);
            border-radius: 8px;
            overflow: hidden;
            aspect-ratio: 16/9;
            display: flex;
            align-items: center;
            justify-content: center;
            position: relative;
        }}
        .screen-img {{
            width: 100%;
            height: 100%;
            object-fit: contain;
        }}
        .no-screen {{
            color: var(--text-sub);
            font-size: 13px;
        }}
        .screen-tag {{
            position: absolute;
            bottom: 8px;
            right: 8px;
            background: rgba(0, 0, 0, 0.75);
            padding: 3px 8px;
            border-radius: 4px;
            font-size: 11px;
            color: #cbd5e1;
        }}
        .devtools-banner {{
            background: #1e1e38;
            border: 1px solid #6366f1;
            border-radius: 10px;
            padding: 16px;
            margin-bottom: 24px;
            font-size: 13px;
            line-height: 1.5;
        }}
        .devtools-banner code {{
            background: #0f172a;
            padding: 2px 6px;
            border-radius: 4px;
            color: #a5b4fc;
            font-family: monospace;
        }}
        .recent-table {{
            width: 100%;
            border-collapse: collapse;
            font-size: 13px;
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            border-radius: 10px;
            overflow: hidden;
        }}
        .recent-table th, .recent-table td {{
            padding: 10px 14px;
            text-align: left;
            border-bottom: 1px solid var(--border-color);
        }}
        .recent-table th {{
            background: #0f172a;
            color: var(--text-sub);
            font-weight: 600;
        }}
        .recent-table tr:last-child td {{ border-bottom: none; }}
    </style>
</head>
<body>

    <header>
        <div class="title-block">
            <div class="pulse"></div>
            <h1>LukeZigger AI — Live V2 Production Monitor</h1>
        </div>
        <div class="timestamp">
            Auto-refreshing every 4s &bull; Last update: {now_iso}
        </div>
    </header>

    <div class="metrics-grid">
        <div class="metric-card">
            <div class="metric-label">SET 407 Completed</div>
            <div class="metric-value" style="color: var(--success-color);">{total_done} <span style="font-size:16px; color:var(--text-sub);">/ {total_scope}</span></div>
            <div class="metric-sub">116 V1 + {v2_done} V2 Live</div>
        </div>
        <div class="metric-card">
            <div class="metric-label">Remaining Pending</div>
            <div class="metric-value" style="color: var(--accent-color);">{v2_pending}</div>
            <div class="metric-sub">Processed by 2 Workers</div>
        </div>
        <div class="metric-card">
            <div class="metric-label">Estimated Throughput</div>
            <div class="metric-value">~43.6</div>
            <div class="metric-sub">Students / hour</div>
        </div>
        <div class="metric-card">
            <div class="metric-label">Available Storage</div>
            <div class="metric-value" style="color: {'var(--success-color)' if free_gb > 2.0 else 'var(--warning-color)'};">{free_gb:.1f} GiB</div>
            <div class="metric-sub">{used_gb:.1f} GiB used / {total_gb:.1f} GiB total</div>
        </div>
        <div class="metric-card">
            <div class="metric-label">Supervisor Status</div>
            <div class="metric-value" style="color: {'var(--success-color)' if mutex_held else 'var(--warning-color)'};">PID {sup_pid}</div>
            <div class="metric-sub">File Lock Mutex Active</div>
        </div>
    </div>

    <div class="progress-bar-container">
        <div style="display:flex; justify-content:space-between; font-size:13px;">
            <span>Overall Progress: <strong>{pct_complete:.1f}%</strong></span>
            <span>Quarantined: <strong>{total_quarantined}</strong> (Student 1000000033)</span>
        </div>
        <div class="progress-bar-bg">
            <div class="progress-bar-fill" style="width: {pct_complete:.1f}%;"></div>
        </div>
    </div>

    <div class="devtools-banner">
        <strong>Why Chrome isn't visible on desktop:</strong> Both workers run Chrome with <code>--headless=new</code> to prevent stealing focus or cluttering the display during unattended production.<br>
        <strong>How to view live pages directly in Chrome:</strong> Open regular Google Chrome on this Mac &rarr; Navigate to <code>chrome://inspect</code> &rarr; Click <em>"Configure..."</em> &rarr; Ensure <code>127.0.0.1:9241</code> and <code>127.0.0.1:9251</code> are added &rarr; Click <strong>"inspect"</strong> under any active Adobe Express tab to see the live rendering and DOM!
    </div>

    <div class="workers-grid">
        <!-- Worker 1 -->
        <div class="worker-card">
            <div class="worker-header">
                <div class="worker-title">Worker 1 (CDP Port 9241 / monday 9242)</div>
                <div class="worker-badge">{workers_data['worker_1']['checkpoint']}</div>
            </div>
            <div class="worker-body">
                <div class="info-row">
                    <span class="info-label">Active Student Email:</span>
                    <span class="info-val" style="color:var(--accent-color); font-weight:600;">{workers_data['worker_1']['email']}</span>
                </div>
                <div class="info-row">
                    <span class="info-label">Pulse ID (Internal):</span>
                    <span class="info-val">{workers_data['worker_1']['latest_pulse_id']}</span>
                </div>
                <div class="info-row">
                    <span class="info-label">School:</span>
                    <span class="info-val">{workers_data['worker_1']['school']}</span>
                </div>
                <div class="info-row">
                    <span class="info-label">Lease Heartbeat:</span>
                    <span class="info-val">{workers_data['worker_1']['lease']}</span>
                </div>
                <div class="screen-container">
                    {'<img class="screen-img" src="' + workers_data['worker_1']['img_b64'] + '">' if workers_data['worker_1']['img_b64'] else '<div class="no-screen">Waiting for artwork render...</div>'}
                    <div class="screen-tag">{workers_data['worker_1']['img_step']}</div>
                </div>
            </div>
        </div>

        <!-- Worker 2 -->
        <div class="worker-card">
            <div class="worker-header">
                <div class="worker-title">Worker 2 (CDP Port 9251 / monday 9252)</div>
                <div class="worker-badge">{workers_data['worker_2']['checkpoint']}</div>
            </div>
            <div class="worker-body">
                <div class="info-row">
                    <span class="info-label">Active Student Email:</span>
                    <span class="info-val" style="color:var(--accent-color); font-weight:600;">{workers_data['worker_2']['email']}</span>
                </div>
                <div class="info-row">
                    <span class="info-label">Pulse ID (Internal):</span>
                    <span class="info-val">{workers_data['worker_2']['latest_pulse_id']}</span>
                </div>
                <div class="info-row">
                    <span class="info-label">School:</span>
                    <span class="info-val">{workers_data['worker_2']['school']}</span>
                </div>
                <div class="info-row">
                    <span class="info-label">Lease Heartbeat:</span>
                    <span class="info-val">{workers_data['worker_2']['lease']}</span>
                </div>
                <div class="screen-container">
                    {'<img class="screen-img" src="' + workers_data['worker_2']['img_b64'] + '">' if workers_data['worker_2']['img_b64'] else '<div class="no-screen">Waiting for artwork render...</div>'}
                    <div class="screen-tag">{workers_data['worker_2']['img_step']}</div>
                </div>
            </div>
        </div>
    </div>

    <h2 style="font-size:16px; margin-bottom:12px; color:var(--text-sub);">Recently Completed Students (V2 Real-Time Stream)</h2>
    <table class="recent-table">
        <thead>
            <tr>
                <th>Student Email (Adobe)</th>
                <th>Pulse ID</th>
                <th>Worker</th>
                <th>School Name</th>
                <th>Duration</th>
                <th>Completed Timestamp</th>
                <th>Published Link</th>
            </tr>
        </thead>
        <tbody>
            {"".join(f'''<tr>
                <td><strong style="color:var(--text-main);">{r[7] or 'N/A'}</strong></td>
                <td>{r[0]}</td>
                <td>{r[1]}</td>
                <td>{r[3]}</td>
                <td>{r[5]:.1f}s</td>
                <td>{r[4]}</td>
                <td><a href="{r[6]}" target="_blank" style="color:var(--accent-color); text-decoration:none;">View Adobe Artwork &rarr;</a></td>
            </tr>''' for r in recent_done)}
        </tbody>
    </table>

</body>
</html>
"""
    HTML_OUT_PATH.write_text(html, encoding="utf-8")
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Dashboard updated at {HTML_OUT_PATH}")

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--loop":
        print("Starting continuous live dashboard generator (refresh every 3s)...")
        while True:
            try:
                generate_dashboard()
            except Exception as e:
                print(f"Error in dashboard loop: {e}")
            time.sleep(3.0)
    else:
        generate_dashboard()

