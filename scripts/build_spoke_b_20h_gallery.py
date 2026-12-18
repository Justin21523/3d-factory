#!/usr/bin/env python3
"""由計時驗收報告產生總見證畫廊 artifacts/verification_v24_mega/index.html。

內容：Stage 3A 各輪與 Stage 3B 五主題的耗時（SVG 長條圖）、門檻檢核、
5 支 1080p 實玩影片、每座世界 4 幀 VLM 審計縮圖與判定。全部離線、相對路徑。
"""
from __future__ import annotations

import glob
import html
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TA = os.path.join(REPO, "artifacts", "timed_acceptance")
OUT_DIR = os.path.join(REPO, "artifacts", "verification_v24_mega")
STAGE_COLORS = {"2d": "#60a5fa", "3d": "#f59e0b", "qc": "#34d399", "retry": "#f87171", "world": "#a78bfa", "other": "#94a3b8"}


def _stage_split(theme: dict) -> dict[str, float]:
    out = {k: 0.0 for k in STAGE_COLORS}
    for s in theme["kit"].get("stage_log", []):
        name, sec = s["stage"], float(s.get("elapsed_s") or 0)
        if "RETRY" in name:
            out["retry"] += sec
        elif name.startswith("1_"):
            out["2d"] += sec
        elif name.startswith("2_"):
            out["3d"] += sec
        else:
            out["qc"] += sec
    out["world"] = float(theme.get("world_elapsed_s") or 0)
    out["other"] = max(0.0, float(theme["total_elapsed_s"]) - sum(out.values()))
    return out


def _bar_svg(rows: list[tuple[str, dict[str, float]]], limit_s: float) -> str:
    w, row_h, left = 900, 30, 260
    scale = (w - left - 20) / max(limit_s, max(sum(r.values()) for _, r in rows))
    h = row_h * len(rows) + 40
    parts = [f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="per-theme wall time">']
    lx = left + limit_s * scale
    parts.append(f'<line x1="{lx:.1f}" y1="0" x2="{lx:.1f}" y2="{h - 30}" stroke="#ef4444" stroke-dasharray="4 3"/>'
                 f'<text x="{lx + 4:.1f}" y="12" fill="#ef4444" font-size="11">{limit_s / 60:.0f} min</text>')
    for i, (label, seg) in enumerate(rows):
        y = 18 + i * row_h
        parts.append(f'<text x="{left - 8}" y="{y + 14}" fill="#e2e8f0" font-size="12" text-anchor="end">{html.escape(label)}</text>')
        x = float(left)
        for k, v in seg.items():
            if v <= 0:
                continue
            ww = v * scale
            parts.append(f'<rect x="{x:.1f}" y="{y}" width="{ww:.1f}" height="20" fill="{STAGE_COLORS[k]}"><title>{k}: {v / 60:.1f} min</title></rect>')
            x += ww
        parts.append(f'<text x="{x + 6:.1f}" y="{y + 14}" fill="#cbd5e1" font-size="11">{sum(seg.values()) / 60:.1f} min</text>')
    lg = 0
    for k, c in STAGE_COLORS.items():
        parts.append(f'<rect x="{left + lg}" y="{h - 18}" width="10" height="10" fill="{c}"/><text x="{left + lg + 14}" y="{h - 9}" fill="#cbd5e1" font-size="11">{k}</text>')
        lg += 80
    parts.append("</svg>")
    return "".join(parts)


def _rel(path: str) -> str:
    return os.path.relpath(path, OUT_DIR)


def _p39_card() -> str:
    """P3-9 FinalLock：法杖冷色發光補做、零雲端冒煙、上採樣預判（資料皆讀實際報告檔）。"""
    parts = []
    wand = os.path.join(REPO, "artifacts", "published", "prop", "steam_tesla_coil_wand_v26b")
    js_p = os.path.join(wand, "job_state.json")
    if os.path.isfile(js_p):
        st = json.load(open(js_p, encoding="utf-8"))
        em = (st.get("stages") or {}).get("emissive") or {}
        vlm_p = os.path.join(wand, "tier2_vlm_audit.json")
        vlm = json.load(open(vlm_p, encoding="utf-8")).get("verdict", {}) if os.path.isfile(vlm_p) else {}
        cmp_jpg = os.path.join(TA, "p39_wand_concepts_before_after.jpg")
        parts.append(f"<h3>法杖 <code>steam_tesla_coil_wand_v26b</code>（v26b 跑完後補做，不算首過）：{html.escape(st.get('status', ''))}</h3>"
                     f"<p>emissive：mode={html.escape(str(em.get('projection_mode')))}、projected_ratio={em.get('projected_ratio')}、"
                     f"IoU={em.get('silhouette_iou')}；VLM confidence={vlm.get('confidence')}、defects={html.escape(json.dumps(vlm.get('defects'), ensure_ascii=False))}</p>"
                     f"<div class=\"frames\"><figure><img src=\"{_rel(cmp_jpg)}\" loading=\"lazy\" alt=\"wand concepts\"/><figcaption>左：v26b 原概念圖（細電弧）；右：P3-9 魔法發光提示</figcaption></figure>"
                     f"<figure><img src=\"{_rel(os.path.join(wand, 'qc_sheet.jpg'))}\" loading=\"lazy\" alt=\"wand qc\"/><figcaption>發佈版 QC sheet</figcaption></figure></div>")
    sm_p = os.path.join(REPO, "artifacts", "smoke_p39", "local_zero_cloud_smoke_report.json")
    if os.path.isfile(sm_p):
        sm = json.load(open(sm_p, encoding="utf-8"))
        s = sm.get("summary", {})
        rows = "".join(f"<tr><td>{html.escape(srv)}</td><td>{html.escape(c['tool'])}</td><td class={'ok' if c['ok'] else 'bad'}>{'OK' if c['ok'] else 'FAIL'}</td><td>{c['elapsed_s']}</td></tr>"
                       for srv, v in sm.get("servers", {}).items() for c in v.get("calls", []))
        parts.append(f"<h3>零雲端冒煙（MCP stdio，{html.escape(sm.get('finished_at', ''))}）：all_ok={sm.get('all_ok')}</h3>"
                     f"<p>工具 {s.get('tools_ok')}/{s.get('tools_called')}（列出 {s.get('tools_listed_total')}）、:8082 {sm.get('local_llm_8082', {}).get('ok')}、"
                     f"Hermes {sm.get('hermes_bridge', {}).get('ok')}、非 loopback 連線攔截 {s.get('zero_cloud_violations')} 次</p>"
                     f"<table><tr><th>server</th><th>tool</th><th>result</th><th>s</th></tr>{rows}</table>")
    return f'<section class="card"><h2>P3-9 FinalLock</h2>{"".join(parts) or "<p>尚未執行</p>"}</section>' if parts else ""


def main() -> int:
    reports = sorted(glob.glob(os.path.join(TA, "stage_*.json")))
    if not reports:
        print("no reports", file=sys.stderr)
        return 1
    docs = [json.load(open(p, encoding="utf-8")) for p in reports]
    s3a = [d for d in docs if d["stage"] == "3a"]
    s3b = [d for d in docs if d["stage"] == "3b" and d.get("mode") != "world_recompile"]
    recompiles = [d for d in docs if d.get("mode") == "world_recompile"]

    rows_3a = [(f"3A {d['suffix']}", _stage_split(d["themes"][0])) for d in s3a if d.get("themes")]
    rows_3b = [(t["world_id"], _stage_split(t)) for d in s3b for t in d.get("themes", [])]

    def check_table(themes: list[dict]) -> str:
        keys = ["wall_time_ok", "first_pass_ok", "all_published", "oom_zero", "vlm_invalid_zero", "unhandled_zero", "world_all_gates"]
        if any("heroes_walk_animated" in t["evaluation"]["checks"] for t in themes):
            keys.append("heroes_walk_animated")
        head = "".join(f"<th>{k}</th>" for k in keys)
        body = ""
        for t in themes:
            ev = t["evaluation"]["checks"]
            k = t["kit"]
            cells = "".join((f"<td class={'ok' if ev[x] else 'bad'}>{'PASS' if ev[x] else 'FAIL'}</td>") if x in ev else "<td>-</td>" for x in keys)
            body += (f"<tr><td>{html.escape(t['world_id'])}</td><td>{t['total_elapsed_s'] / 60:.1f}</td>"
                     f"<td>{k.get('published_count')}/{k.get('item_count')}</td><td>{k.get('first_pass_published')}</td>"
                     f"<td>{k.get('oom_count')}</td>{cells}</tr>")
        return f"<table><tr><th>theme</th><th>min</th><th>published</th><th>1st pass</th><th>OOM</th>{head}</tr>{body}</table>"

    world_cards = ""
    for d in s3b:
        for t in d.get("themes", []):
            wid = t["world_id"]
            wdir = os.path.join(REPO, "artifacts", "worlds", wid)
            cert_p = os.path.join(wdir, "world_gate_certificate.json")
            cert = json.load(open(cert_p, encoding="utf-8")) if os.path.isfile(cert_p) else {}
            mp4 = os.path.join(wdir, "witness", "walkthrough_threejs.mp4")
            if not os.path.isfile(mp4):  # 2026-12-18 08:25 起部分 witness 被外部改名為 walkthrough_threejs<N>.mp4（非本產線所為）
                alt = sorted(glob.glob(os.path.join(wdir, "witness", "walkthrough_threejs*.mp4")))
                mp4 = alt[0] if alt else mp4
            video = (f'<video controls muted loop playsinline preload="metadata" src="{_rel(mp4)}"></video>'
                     if os.path.isfile(mp4) else "<p>no video</p>")
            frames = ""
            for f in (cert.get("w6", {}).get("vlm_audit", {}) or {}).get("frames", []):
                jp = os.path.join(wdir, "witness", f["frame"])
                flags = [k for k, v in f.items() if v is True and k != "clean"]
                frames += (f'<figure><img src="{_rel(jp)}" loading="lazy" alt="{html.escape(f["frame"])}"/>'
                           f'<figcaption class={"ok" if f.get("clean") else "bad"}>{"clean" if f.get("clean") else ", ".join(flags) or "invalid"}</figcaption></figure>')
            gates = " ".join(f'<span class={"ok" if g["passed"] else "bad"}>{g["id"]}</span>' for g in cert.get("gates", []))
            wv = os.path.join(wdir, "witness", "water_view.jpg")
            if os.path.isfile(wv):
                frames += f'<figure><img src="{_rel(wv)}" loading="lazy" alt="water view"/><figcaption class=ok>水面俯視</figcaption></figure>'
            w8 = next((g.get("detail", "") for g in cert.get("gates", []) if g["id"] == "W8"), "")
            ur_p = os.path.join(wdir, "unity_export", "unity_import_report.json")
            unity_line = ""
            if os.path.isfile(ur_p):
                ur = json.load(open(ur_p, encoding="utf-8"))
                hero_clips = {i["name"]: i.get("animation_clips") for i in ur.get("items", []) if i.get("role") == "hero"}
                unity_line = (f'<p>Unity {html.escape(str(ur.get("unity_version")))}＋glTFast {html.escape(str(ur.get("gltfast_package")))} 真實匯入：'
                              f'{ur.get("imported")} 件、失敗 {ur.get("failed")}、NavMesh 三角形 {ur.get("navmesh_triangles")}、'
                              f'英雄動畫 {html.escape(json.dumps(hero_clips, ensure_ascii=False))}</p>')
            ha = t.get("hero_animations")
            hero_line = f'<p>英雄動畫軌：{html.escape(json.dumps(ha, ensure_ascii=False))}</p>' if ha is not None else ""
            world_cards += (f'<section class="card"><h3>{html.escape(t["theme_name"])} — <code>{html.escape(wid)}</code></h3>'
                            f'<p>{gates} · archetype <code>{html.escape(t["layout_archetype"])}</code> · GL: {html.escape(str(cert.get("w6", {}).get("gl_renderer", "")))}</p>'
                            f'<p style="font-size:12px">W8: {html.escape(w8)}</p>{hero_line}{unity_line}'
                            f'{video}<div class="frames">{frames}</div></section>')

    orig_cards = ""
    orig_root = os.path.join(TA, "v25_original_witness")
    for wid in sorted(os.listdir(orig_root)) if os.path.isdir(orig_root) else []:
        cp = os.path.join(orig_root, wid, "world_gate_certificate.json")
        if not os.path.isfile(cp):
            continue
        cert = json.load(open(cp, encoding="utf-8"))
        gates = " ".join(f'<span class={"ok" if g["passed"] else "bad"}>{g["id"]}</span>' for g in cert.get("gates", []))
        w8 = next((g.get("detail", "") for g in cert.get("gates", []) if g["id"] == "W8"), "")
        frames = ""
        for f in (cert.get("w6", {}).get("vlm_audit", {}) or {}).get("frames", []):
            jp = os.path.join(orig_root, wid, f["frame"])
            flags = [k for k, v in f.items() if v is True and k != "clean"]
            tip = html.escape(" | ".join(f.get("defects") or []))
            frames += (f'<figure title="{tip}"><img src="{_rel(jp)}" loading="lazy" alt="{html.escape(f["frame"])}"/>'
                       f'<figcaption class={"ok" if f.get("clean") else "bad"}>{"clean" if f.get("clean") else ", ".join(flags) or "invalid"}</figcaption></figure>')
        orig_cards += (f'<section class="card"><h3><code>{html.escape(wid)}</code>（3B 從零原始結果）</h3><p>{gates}</p>'
                       f'<p style="font-size:12px">W8: {html.escape(w8)}</p><div class="frames">{frames}</div></section>')

    rec_summary = ""
    for d in recompiles:
        rows = ""
        for t in d.get("themes", []):
            gates = " ".join(f'<span class={"ok" if g["passed"] else "bad"}>{g["id"]}</span>' for g in (t.get("world") or {}).get("gates", []))
            rem = t.get("remediation") or {}
            rows += (f"<tr><td>{html.escape(t['world_id'])}</td><td>{html.escape(', '.join(t.get('remediation_items') or []) or '-')}</td>"
                     f"<td>{html.escape(str(rem.get('published_count', '-')))}/{html.escape(str(rem.get('item_count', '-')))}</td>"
                     f"<td>{t.get('world_elapsed_s', '-')}</td><td>{gates}</td></tr>")
        rec_summary += (f"<p>耗時 {d.get('elapsed_s', 0) / 60:.1f} 分 · Unity 抽測：{html.escape(json.dumps(d.get('unity_spot_check'), ensure_ascii=False))}"
                        f" · RAG 命中率：{(d.get('rag') or {}).get('hit_rate')}"
                        f" · 跨世界差異：{html.escape(json.dumps({k: v for k, v in (d.get('cross_world_divergence') or {}).items() if k in ('ok', 'world_count', 'min_mean_dist_m', 'error')}, ensure_ascii=False))}</p>"
                        f"<table><tr><th>world</th><th>補做資產</th><th>補做發佈</th><th>世界秒數</th><th>W1–W9</th></tr>{rows}</table>")

    s3b_summary = ""
    for d in s3b:
        s3b_summary += (f"<p>總牆上時間 <b>{d.get('total_elapsed_s', 0) / 3600:.2f} h</b>（上限 4.0 h：{'PASS' if d.get('total_time_ok') else 'FAIL'}）"
                        f" · Unity 抽測：{html.escape(json.dumps(d.get('unity_spot_check'), ensure_ascii=False))}"
                        f" · RAG 命中率：{(d.get('rag') or {}).get('hit_rate')}"
                        f" · 跨世界差異：{html.escape(json.dumps({k: v for k, v in (d.get('cross_world_divergence') or {}).items() if k in ('ok', 'min_pair_mean_dist_m', 'error')}, ensure_ascii=False))}</p>")

    page = f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"/><link rel="icon" href="data:,"/>
<title>Spoke B 20h 自主結案見證畫廊</title><style>
body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:24px;max-width:1280px}}
.card{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:16px;margin:16px 0}}
table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{border-bottom:1px solid #334155;padding:6px;text-align:left}}
.ok{{color:#22c55e;font-weight:600}}.bad{{color:#ef4444;font-weight:600}}video{{width:100%;max-width:960px;border-radius:8px}}
.frames{{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:8px}}img{{width:100%;border-radius:6px}}
figure{{margin:0}}figcaption{{font-size:12px}}code{{color:#93c5fd}}</style></head><body>
<h1>Spoke B 20h 自主結案見證畫廊</h1>
<p>資料來源：<code>artifacts/timed_acceptance/*.json</code>（真實計時）、各世界 <code>world_gate_certificate.json</code>。</p>
<section class="card"><h2>Stage 3A 單主題快篩（各輪）</h2>{_bar_svg(rows_3a, 45 * 60) if rows_3a else ''}{check_table([d['themes'][0] for d in s3a if d.get('themes')])}</section>
<section class="card"><h2>Stage 3B 五大主題全量大考</h2>{s3b_summary}{_bar_svg(rows_3b, 45 * 60) if rows_3b else '<p>尚未完成</p>'}{check_table([t for d in s3b for t in d.get('themes', [])])}</section>
{_p39_card()}
<section class="card"><h2>修正後世界重編（不計入 3B 從零計時；資產沿用 v25 從零生成結果）</h2>{rec_summary or '<p>尚未執行</p>'}</section>
<h2>五座世界（修正後重編）：1080p 實玩錄影與 4 幀 VLM 審計</h2>{world_cards or '<p>尚未完成</p>'}
<h2>3B 從零原始審計幀（修正前，滑鼠停留可看 VLM 缺陷描述）</h2>{orig_cards or '<p>無</p>'}
</body></html>"""
    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, "index.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(page)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
