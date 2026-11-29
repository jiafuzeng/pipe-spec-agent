"""Conditional inspection planning for high-water pipes without a drawdown option."""

import re
from decimal import Decimal


CLAUSES = (
    "3.0.8", "3.0.9", "3.0.19", "4.1.1", "4.1.2", "4.1.3",
    "5.1.1", "5.1.2", "5.2.1", "5.3.1", "5.3.2", "5.3.5", "表5.3.7",
    "5.3.8", "5.3.9", "5.4.3", "5.4.4", "5.4.5", "6.1.2", "7.1.2", "7.4.1", "9.0.1",
)


def high_water_site(question):
    if not re.search(r"不具备停水降水|无法(?:停水)?降水|不能(?:停水)?降水", question):
        return None
    diameter = re.search(r"\bDN\s*(\d+)", question, re.I)
    water = re.search(r"(?:水位|充满度)(?:约为|约|为|达|是|[:：])?\s*(\d+(?:\.\d+)?)\s*%", question)
    if not diameter or not water:
        return None
    diameter, percent = int(diameter[1]), Decimal(water[1])
    depth = diameter * percent / 100
    if 50 < percent <= 100 and 0 < diameter < 1200 and depth > 300:
        return diameter, percent, depth
    return None


def _pulse_width(diameter, table):
    for lower, upper, width in re.findall(r"\|\s*(\d+)\s*[～~—-]\s*(\d+)\s*\|\s*(\d+)\s*\|", table):
        if int(lower) < diameter < int(upper):
            return width
    return None


def inspection_plan(site, evidence, site_inputs):
    diameter, percent, depth = site
    facts = "\n".join(site_inputs)
    lines = [
        "### 初选方案",
    ]

    def supported(text, *refs):
        if all(ref in evidence for ref in refs):
            return text
        return ""

    def section(title, entries):
        if entries := list(filter(None, entries)):
            lines.extend(["", f"### {title}", "", *entries])

    if recommendation := supported(
        "**建议先检查井，再用声纳调查水下轮廓和积泥。** 开测前需核实探头通行条件。", "9.0.1", "5.1.1", "5.1.2", "5.4.3"
    ):
        lines.extend(["", recommendation])
    lines.extend(["", f"已知条件为 **DN{diameter}**、水位约 **{percent:g}%**，折算水深约 **{depth:g} mm**。"])

    asks = []
    if not re.search(r"(?:只查|仅查|只做|仅做|目标[为是]).{0,10}(?:淤积|积泥|结构)|(?:还需|还要|需要)核实结构", facts):
        asks.append(supported("- **检测目标**　只查淤积，还是还要核实结构性缺陷？", "5.4.3", "5.4.5"))
    missing_inputs = [
        label for label, pattern in (
            ("管段长度", r"管段长度\s*(?:为|约|[:：])?\s*\d+"),
            ("实测流速", r"流速\s*(?:为|约|[:：])?\s*\d+"),
            ("流向", r"流向\s*(?:为|[:：])?\s*(?!未知|待测|未确认)\S+"),
            ("起止井的布放与回收条件", r"(?:两端|起止)井.{0,12}(?:可|能|无法|不能).{0,8}(?:布放|回收)"),
        ) if not re.search(pattern, facts)
    ]
    if missing_inputs:
        asks.append(supported(
            "- **管段与井况**　请提供" + "、".join(missing_inputs) + "，以便安排推进和分段。",
            "3.0.8", "3.0.9", "5.3.2",
        ))
    obstruction = re.search(r"无法通过|不能通过|(?<!不)会埋(?:没|住)探头|异物阻挡探头", facts)
    passable = re.search(r"(?:探头|设备).{0,8}(?:可|能)(?:稳定|正常|安全)?通过|不会埋(?:没|住)探头", facts)
    if not (obstruction or passable):
        asks.append(supported("- **探头通行**　积泥或异物是否会阻挡、缠绕或埋没探头？", "5.1.2"))
    section("请确认开测条件", asks)
    if obstruction and (stop := supported("已报告探头通行受阻，当前应暂停声纳作业。", "5.1.2")):
        lines.extend(["", stop])

    methods = [
        supported("| 声纳 | 有条件首选 | 水深大于 300 mm，可调查水下轮廓和积泥。 |", "5.1.1", "5.4.3"),
        supported(f"| 电视检测（CCTV） | 暂缓 | 水位超过管径的 20%（{diameter / 5:g} mm），现场无法降水。 |", "4.1.1", "4.1.2"),
        supported(f"| 管道潜望镜（QV） | 不作主检 | 水位不宜大于管径的 1/2（{diameter / 2:g} mm），还需核对管段长度。 |", "6.1.2"),
        supported("| 人员入管 | 当前不适用 | 充满度超过 50% 上限。 |", "7.1.2"),
        supported("| 潜水检查 | 当前不适用 | 管径小于 1200 mm 下限。 |", "7.4.1"),
    ]
    if method_rows := list(filter(None, methods)):
        section("方法选择", ["| 方法 | 本次判断 | 主要原因 |", "| --- | --- | --- |", *method_rows])

    pulse = _pulse_width(diameter, evidence.get("表5.3.7", {}).get("quote", ""))
    preparation = supported(
        "**布放与校准**　使用适配管径的声纳探头和稳定的承载装置，宜采用探头位置镂空的漂浮器。取本管段水样实测声速并校准。",
        "5.2.1", "5.3.1", "5.3.5",
    )
    if pulse:
        pulse_note = f"该管径对应的脉冲宽度为 **{pulse} μs**。"
        preparation = f"{preparation} {pulse_note}" if preparation else pulse_note
    steps = [
        supported("**踏勘与检查井检查**　检查井检查应在管道检测之前进行，核对井内构造、水位和淤积。", "3.0.8", "9.0.1"),
        preparation,
        supported("**采集与记录**　探头宜顺水流沿管轴推进，速度不宜超过 **0.1 m/s**，异常处加密采样。", "5.3.2", "5.3.8", "5.3.9"),
    ]
    section("设备与检测顺序（开测条件确认后）", [
        f"{number}. {step}" for number, step in enumerate(filter(None, steps), 1)
    ])
    section("安全要求", [
        supported("- 将道路交通组织纳入方案。现场检测人员不少于 2 人，现场作业遵循 CJJ 6，设备安全性能遵循 GB 3836。", "3.0.9", "3.0.19"),
        supported("- 探头受阻无法前行、缠绕或遮盖导致断面不完整、埋泥造成图像变异时，应中止检测。", "5.1.2"),
    ])
    section("交付成果", [
        supported("- 提交声纳轮廓图和积泥纵断面图，标明管径、积泥深度与采样位置。", "5.4.3", "5.4.4"),
        supported("- 如需核实结构性缺陷，待满足水位控制和疏通清洗条件后采用 CCTV，或以其他符合条件的方式检测评估。", "4.1.1", "4.1.2", "4.1.3", "5.4.5"),
    ])
    if missing := [ref for ref in CLAUSES if ref not in evidence]:
        lines.extend(["", "仍需核对的条款：" + "、".join(missing) + "。"])
    return "\n".join(lines), any(asks)
