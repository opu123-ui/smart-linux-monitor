from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Circle, Drawing, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from database import REPORTS_DIR, get_db

NAVY = colors.HexColor("#0f172a")
SLATE = colors.HexColor("#1e293b")
MUTED = colors.HexColor("#64748b")
BORDER = colors.HexColor("#cbd5e1")
LIGHT_BG = colors.HexColor("#f8fafc")
CYAN = colors.HexColor("#0891b2")
VIOLET = colors.HexColor("#7c3aed")
EMERALD = colors.HexColor("#059669")
AMBER = colors.HexColor("#d97706")
ROSE = colors.HexColor("#dc2626")


def _status_color(val: float, warn: float = 70.0, crit: float = 85.0) -> colors.Color:
    if val >= crit:
        return ROSE
    if val >= warn:
        return AMBER
    return EMERALD


def _build_utilization_chart(cpu: float, mem: float, disk: float, swap: float) -> Drawing:
    w, h = 480, 125
    d = Drawing(w, h)
    d.add(Rect(0, 0, w, h, fillColor=LIGHT_BG, strokeColor=BORDER, strokeWidth=0.75, rx=6, ry=6))
    d.add(String(14, h - 18, "Current Resource Utilization (%)", fontName="Helvetica-Bold", fontSize=10, fillColor=NAVY))

    items = [
        ("CPU", cpu, CYAN),
        ("RAM", mem, VIOLET),
        ("Disk /", disk, EMERALD),
        ("Swap", swap, AMBER),
    ]

    bar_x = 80
    bar_max_w = 330
    y = h - 42
    for label, pct, col in items:
        clamped = max(0.0, min(100.0, float(pct)))
        bar_col = ROSE if clamped >= 85 else col
        d.add(String(16, y + 3, label, fontName="Helvetica-Bold", fontSize=9, fillColor=SLATE))
        d.add(Rect(bar_x, y, bar_max_w, 13, fillColor=colors.HexColor("#e2e8f0"), strokeWidth=0, rx=3, ry=3))
        fill_w = max(2.0, bar_max_w * (clamped / 100.0)) if clamped > 0 else 0
        if fill_w > 0:
            d.add(Rect(bar_x, y, fill_w, 13, fillColor=bar_col, strokeWidth=0, rx=3, ry=3))
        d.add(String(bar_x + bar_max_w + 10, y + 3, f"{clamped:.1f}%", fontName="Helvetica-Bold", fontSize=9, fillColor=NAVY))
        y -= 22

    return d


def _build_trend_chart(history: List[Dict[str, Any]]) -> Drawing:
    w, h = 480, 135
    d = Drawing(w, h)
    d.add(Rect(0, 0, w, h, fillColor=LIGHT_BG, strokeColor=BORDER, strokeWidth=0.75, rx=6, ry=6))
    d.add(String(14, h - 18, "Historical Telemetry Trend (CPU % vs RAM %)", fontName="Helvetica-Bold", fontSize=10, fillColor=NAVY))

    # Legend
    d.add(Rect(340, h - 17, 10, 6, fillColor=CYAN, strokeWidth=0))
    d.add(String(354, h - 17, "CPU %", fontName="Helvetica", fontSize=8, fillColor=SLATE))
    d.add(Rect(405, h - 17, 10, 6, fillColor=VIOLET, strokeWidth=0))
    d.add(String(419, h - 17, "RAM %", fontName="Helvetica", fontSize=8, fillColor=SLATE))

    px0, py0, pw, ph = 38, 22, 424, 86
    for pct in (0, 25, 50, 75, 100):
        yy = py0 + (pct / 100.0) * ph
        d.add(Line(px0, yy, px0 + pw, yy, strokeColor=colors.HexColor("#e2e8f0"), strokeWidth=0.6))
        d.add(String(10, yy - 3, f"{pct}%", fontName="Helvetica", fontSize=7, fillColor=MUTED))

    if len(history) < 2:
        d.add(String(px0 + 120, py0 + 38, "Collecting telemetry samples (need 2+ data points)...", fontName="Helvetica-Oblique", fontSize=9, fillColor=MUTED))
        return d

    pts = history[-30:]
    n = len(pts)
    cpu_coords: List[float] = []
    mem_coords: List[float] = []
    for idx, row in enumerate(pts):
        xx = px0 + (idx / max(1, n - 1)) * pw
        cy = py0 + (max(0.0, min(100.0, float(row.get("cpu_pct", 0)))) / 100.0) * ph
        my = py0 + (max(0.0, min(100.0, float(row.get("mem_pct", 0)))) / 100.0) * ph
        cpu_coords.extend([xx, cy])
        mem_coords.extend([xx, my])

    d.add(PolyLine(cpu_coords, strokeColor=CYAN, strokeWidth=1.8))
    d.add(PolyLine(mem_coords, strokeColor=VIOLET, strokeWidth=1.8))
    d.add(Circle(cpu_coords[-2], cpu_coords[-1], 2.5, fillColor=CYAN, strokeColor=CYAN))
    d.add(Circle(mem_coords[-2], mem_coords[-1], 2.5, fillColor=VIOLET, strokeColor=VIOLET))
    return d


def _draw_footer(canvas, doc) -> None:
    canvas.saveState()
    canvas.setStrokeColor(BORDER)
    canvas.setLineWidth(0.5)
    canvas.line(18 * mm, 14 * mm, A4[0] - 18 * mm, 14 * mm)
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(MUTED)
    canvas.drawString(18 * mm, 9 * mm, "SysPulse OS — Smart Linux System Monitoring & Resource Management Tool")
    canvas.drawRightString(A4[0] - 18 * mm, 9 * mm, f"Page {doc.page}")
    canvas.restoreState()


def generate_executive_pdf(
    generated_by: str,
    metrics: Dict[str, Any],
    diagnostics: Dict[str, Any],
    processes: List[Dict[str, Any]],
    security_audit: Dict[str, Any],
) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ts_slug = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"SysPulse_Report_{ts_slug}.pdf"
    pdf_path = REPORTS_DIR / filename

    with get_db() as conn:
        hist_rows = conn.execute(
            "SELECT timestamp, cpu_pct, mem_pct, disk_pct FROM metrics_history ORDER BY id DESC LIMIT 30"
        ).fetchall()
        alert_rows = conn.execute(
            "SELECT timestamp, severity, metric, message FROM alerts ORDER BY id DESC LIMIT 8"
        ).fetchall()

    history = [dict(r) for r in reversed(hist_rows)]
    recent_alerts = [dict(r) for r in alert_rows]

    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=20 * mm,
        title="SysPulse OS Executive Report",
        author=generated_by,
    )

    styles = getSampleStyleSheet()
    sec_title = ParagraphStyle(
        "SecTitle",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=12,
        textColor=NAVY,
        spaceBefore=12,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "Body",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=SLATE,
    )

    sys_info = metrics.get("system", {})
    cpu = metrics.get("cpu", {})
    mem = metrics.get("memory", {})
    disk = metrics.get("disk", {})
    net = metrics.get("network", {})

    health_score = int(diagnostics.get("health_score", 95))
    health_status = str(diagnostics.get("status", "OPTIMAL"))
    recommendations = diagnostics.get("recommendations", []) or ["System operating within healthy parameters."]

    story: List[Any] = []

    # Header Banner
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    header_data = [
        [
            Paragraph(
                "<font color='#22d3ee' size='16'><b>SysPulse OS</b></font><br/>"
                "<font color='#e2e8f0' size='10'>Executive Linux System Health &amp; Resource Audit Report</font>",
                body_style,
            ),
            Paragraph(
                f"<font color='#cbd5e1' size='8'><b>Generated:</b> {escape(now_str)}<br/>"
                f"<b>Requested By:</b> {escape(generated_by)}<br/>"
                f"<b>Host:</b> {escape(str(sys_info.get('hostname', 'linux-host')))}</font>",
                ParagraphStyle("HdrRight", parent=body_style, alignment=2),
            ),
        ]
    ]
    header_tbl = Table(header_data, colWidths=[300, 180])
    header_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), NAVY),
                ("PADDING", (0, 0), (-1, -1), 12),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROUNDEDCORNERS", [6, 6, 6, 6]),
            ]
        )
    )
    story.append(header_tbl)
    story.append(Spacer(1, 10))

    # Host & Health Summary Strip
    score_col = "#059669" if health_score >= 80 else ("#d97706" if health_score >= 55 else "#dc2626")
    kpi_data = [
        [
            Paragraph(f"<b>Health Score</b><br/><font color='{score_col}' size='15'><b>{health_score}/100</b></font><br/><font size='8' color='#64748b'>{escape(health_status)}</font>", body_style),
            Paragraph(f"<b>Operating System</b><br/><font size='9'>{escape(str(sys_info.get('os', 'Linux')))}</font><br/><font size='8' color='#64748b'>Kernel {escape(str(sys_info.get('kernel', '-')))}</font>", body_style),
            Paragraph(f"<b>Compute Specs</b><br/><font size='9'>{sys_info.get('cpu_cores', 1)} CPU Cores ({escape(str(sys_info.get('arch', 'x86_64')))})</font><br/><font size='8' color='#64748b'>Uptime: {escape(str(sys_info.get('uptime', '-')))}</font>", body_style),
        ]
    ]
    kpi_tbl = Table(kpi_data, colWidths=[125, 190, 165])
    kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), LIGHT_BG),
                ("BOX", (0, 0), (-1, -1), 0.75, BORDER),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, BORDER),
                ("PADDING", (0, 0), (-1, -1), 9),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(kpi_tbl)
    story.append(Spacer(1, 10))

    # Resource Utilization Visual Bar Chart
    story.append(
        _build_utilization_chart(
            float(cpu.get("percent", 0)),
            float(mem.get("percent", 0)),
            float(disk.get("root_percent", 0)),
            float(mem.get("swap_pct", 0)),
        )
    )
    story.append(Spacer(1, 8))

    # Historical Trend Chart
    story.append(_build_trend_chart(history))
    story.append(Spacer(1, 6))

    # Detailed Resource Breakdown Table
    story.append(Paragraph("1. Detailed Telemetry Snapshot", sec_title))
    metrics_rows = [
        ["Subsystem", "Current Utilization", "Detailed Metrics"],
        [
            "CPU & Load",
            f"{cpu.get('percent', 0)}%",
            f"Load Average (1m / 5m / 15m): {cpu.get('load_1m', 0)} / {cpu.get('load_5m', 0)} / {cpu.get('load_15m', 0)}",
        ],
        [
            "RAM Memory",
            f"{mem.get('percent', 0)}%",
            f"Used: {mem.get('used_mb', 0)} MB / Total: {mem.get('total_mb', 0)} MB (Available: {mem.get('available_mb', 0)} MB)",
        ],
        [
            "Swap Space",
            f"{mem.get('swap_pct', 0)}%",
            f"Used: {mem.get('swap_used_mb', 0)} MB / Total: {mem.get('swap_total_mb', 0)} MB",
        ],
        [
            "Root Disk (/)",
            f"{disk.get('root_percent', 0)}%",
            f"Used: {disk.get('root_used_gb', 0)} GB / Total: {disk.get('root_total_gb', 0)} GB (Free: {disk.get('root_avail_gb', 0)} GB)",
        ],
        [
            "Network I/O",
            f"RX {net.get('rx_kbps', 0)} KB/s",
            f"Download: {net.get('rx_kbps', 0)} KB/s | Upload: {net.get('tx_kbps', 0)} KB/s",
        ],
    ]
    m_tbl = Table(metrics_rows, colWidths=[95, 95, 290])
    m_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), SLATE),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_BG]),
                ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(m_tbl)

    # Top Processes Table
    story.append(Paragraph("2. Top Active Linux Processes", sec_title))
    proc_rows = [["PID", "User", "Process Name", "CPU %", "RAM %", "State", "Nice"]]
    for p in (processes or [])[:10]:
        proc_rows.append(
            [
                str(p.get("pid", "-")),
                str(p.get("user", "-"))[:14],
                str(p.get("name", "-"))[:22],
                f"{p.get('cpu', 0)}%",
                f"{p.get('mem', 0)}%",
                str(p.get("stat", "-")),
                str(p.get("nice", 0)),
            ]
        )
    if len(proc_rows) == 1:
        proc_rows.append(["-", "-", "No process data captured", "-", "-", "-", "-"])

    p_tbl = Table(proc_rows, colWidths=[50, 80, 145, 55, 55, 55, 40])
    p_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), SLATE),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_BG]),
                ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(p_tbl)

    # Security Audit Summary
    story.append(Paragraph("3. Linux Security Audit Summary", sec_title))
    active_users = security_audit.get("active_users", []) or []
    open_ports = security_audit.get("open_ports", []) or []
    sec_rows = [
        ["Security Check", "Observed Status"],
        ["Firewall (UFW)", str(security_audit.get("firewall_status", "Unknown"))],
        ["Active Interactive Sessions", f"{len(active_users)} session(s)"],
        ["Open Listening Sockets", f"{len(open_ports)} port(s)"],
        ["Failed Auth/SSH Attempts", str(security_audit.get("failed_login_count", 0))],
    ]
    s_tbl = Table(sec_rows, colWidths=[170, 310])
    s_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), SLATE),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_BG]),
                ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(s_tbl)

    # Recommendations & Recent Alerts
    story.append(Paragraph("4. Diagnostics, Recommendations &amp; Recent Alerts", sec_title))
    for rec in recommendations[:6]:
        story.append(Paragraph(f"&bull; {escape(str(rec))}", body_style))

    if recent_alerts:
        story.append(Spacer(1, 6))
        story.append(Paragraph("<b>Recent Threshold Alerts:</b>", body_style))
        for al in recent_alerts[:5]:
            story.append(
                Paragraph(
                    f"<font color='#b91c1c'>[{escape(str(al['severity']))}]</font> "
                    f"{escape(str(al['timestamp']))} — {escape(str(al['message']))}",
                    body_style,
                )
            )

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return pdf_path
