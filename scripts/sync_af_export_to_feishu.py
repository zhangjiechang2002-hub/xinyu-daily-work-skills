from __future__ import annotations

import csv
import math
import json
import uuid
import os
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests


BASE = "https://open.feishu.cn"
HEADER_ROW = 2
DATA_START_ROW = 3
DATA_WHITE = "#ffffff"
FONT_BLACK = "#000000"
QUALITY_GREEN = "#d9ead3"
QUALITY_YELLOW = "#fff2cc"
QUALITY_RED = "#f4cccc"
PLATFORM_CPI_THRESHOLDS = {"GP": 3, "IOS": 10}

_TOKEN: dict[str, Any] = {"value": None, "expires": 0.0}


def _api(method: str, path: str, *, headers=None, params=None, json=None, check=True):
    last_error = None
    for attempt in range(5):
        try:
            response = requests.request(
                method,
                BASE + path,
                headers=headers,
                params=params,
                json=json,
                timeout=60,
            )
            response.raise_for_status()
            payload = response.json()
            if check and payload.get("code") != 0:
                raise RuntimeError(f"{method} {path}: {payload}")
            return payload
        except (requests.RequestException, RuntimeError) as exc:
            last_error = exc
            if attempt == 4:
                raise
            time.sleep(2 + attempt * 2)
    raise last_error


def token_headers() -> dict[str, str]:
    now = time.time()
    if not _TOKEN["value"] or now >= _TOKEN["expires"]:
        app_id = os.environ.get("FEISHU_APP_ID")
        app_secret = os.environ.get("FEISHU_APP_SECRET")
        if not app_id or not app_secret:
            raise RuntimeError("FEISHU_APP_ID and FEISHU_APP_SECRET must be set")
        payload = _api(
            "POST",
            "/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
        )
        _TOKEN["value"] = payload["tenant_access_token"]
        _TOKEN["expires"] = now + int(payload.get("expire", 7200)) - 300
    return {"Authorization": f"Bearer {_TOKEN['value']}"}


def query_sheets(headers: dict[str, str], spreadsheet_token: str):
    payload = _api(
        "GET",
        f"/open-apis/sheets/v3/spreadsheets/{spreadsheet_token}/sheets/query",
        headers=headers,
    )
    return payload["data"]["sheets"]


def read_sheet_values(
    headers: dict[str, str], spreadsheet_token: str, sheet_id: str, end_row: int = 2000
):
    cell_range = f"{sheet_id}!A1:AZ{end_row}"
    encoded = urllib.parse.quote(cell_range, safe="!:")
    payload = _api(
        "GET",
        f"/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values/{encoded}",
        headers=headers,
        params={"valueRenderOption": "UnformattedValue"},
    )
    return payload["data"]["valueRange"].get("values") or []


def _split_range(cell_range: str):
    match = re.fullmatch(r"([^!]+)!([A-Z]+)(\d+):([A-Z]+)(\d+)", cell_range)
    if not match:
        return None
    return match.groups()


def update_values(
    headers: dict[str, str], spreadsheet_token: str, cell_range: str, values: list[list[Any]]
):
    if not values:
        return
    parsed = _split_range(cell_range)
    width = max((len(row) for row in values), default=1)
    max_rows = max(1, 4000 // max(1, width))
    if parsed and len(values) > max_rows:
        sheet_id, start_col, start_row, end_col, _end_row = parsed
        start_row_num = int(start_row)
        for offset in range(0, len(values), max_rows):
            chunk = values[offset : offset + max_rows]
            chunk_start = start_row_num + offset
            chunk_end = chunk_start + len(chunk) - 1
            update_values(
                headers,
                spreadsheet_token,
                f"{sheet_id}!{start_col}{chunk_start}:{end_col}{chunk_end}",
                chunk,
            )
        return
    payload = _api(
        "PUT",
        f"/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values",
        headers={**headers, "Content-Type": "application/json"},
        json={"valueRange": {"range": cell_range, "values": values}},
    )
    return payload.get("data")


def set_styles(headers: dict[str, str], spreadsheet_token: str, styles: list[dict[str, Any]]):
    for entry in styles:
        style = entry.get("style", {})
        if "fontSize" in style:
            style.setdefault("font", {})["fontSize"] = style.pop("fontSize")
    expanded = []
    for item in styles:
        ranges = item.get("ranges") or []
        for offset in range(0, len(ranges), 100):
            expanded.append({**item, "ranges": ranges[offset : offset + 100]})
    for offset in range(0, len(expanded), 20):
        _api(
            "PUT",
            f"/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/styles_batch_update",
            headers={**headers, "Content-Type": "application/json"},
            json={"data": expanded[offset : offset + 20]},
        )


def column_letter(index: int) -> str:
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def contiguous_ranges(rows: list[int], sheet_id: str, start_col: str, end_col: str):
    values = sorted(set(rows))
    if not values:
        return []
    result = []
    start = previous = values[0]
    for row in values[1:]:
        if row == previous + 1:
            previous = row
            continue
        result.append(f"{sheet_id}!{start_col}{start}:{end_col}{previous}")
        start = previous = row
    result.append(f"{sheet_id}!{start_col}{start}:{end_col}{previous}")
    return result


def load_export(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _number(value: Any):
    if value in (None, ""):
        return None
    text = str(value).strip().replace(",", "").replace("$", "")
    if not text:
        return None
    percent = text.endswith("%")
    if percent:
        text = text[:-1]
    try:
        number = float(text)
    except ValueError:
        return None
    return (number / 100 if percent else number) if math.isfinite(number) else None


def channel_from_ad_and_campaign(ad: str, campaign: str):
    # Campaign is authoritative: descriptions such as TT优秀素材 do not change Meta.
    for text in (campaign.lower(), ad.lower()):
        if "metaads" in text or "facebook" in text:
            return "facebook"
        if "tiktokads" in text or "tiktok" in text:
            return "tiktok"
    return ""


def mode_from_ad(ad: str, channel: str):
    if str(channel).lower() == "tiktok":
        return "VO"
    match = re.search(r"(?:^|[_\-\s])(?P<mode>AEO|MAI|VO|MCO)(?:[_\-\s]|$)", str(ad), re.I)
    return ("VO" if match["mode"].upper() == "MCO" else match["mode"].upper()) if match else ""


def _material_direction(ad: str):
    match = re.search(r"[（(]([^）)]+)[）)]", ad or "")
    if not match:
        return ""
    parts = [part.strip() for part in match[1].split("_") if part.strip()]
    return parts[1] if len(parts) >= 2 else parts[0] if parts else ""


def _material_type(campaign: str, ad: str):
    for text in (ad, campaign):
        match = re.search(r"图片|视频", text)
        if match:
            return match[0]
    if re.search(r"\.(png|jpe?g|webp)(?:_|$)", ad, re.I):
        return "图片"
    if re.search(r"\.(mp4|mov)(?:_|$)", ad, re.I):
        return "视频"
    return ""


FIELD_MAP = {
    "广告系列": "Campaign",
    "Ad": "Ad",
    "cost": "消耗",
    "首日ROI": "首日ROI-lxw",
    "3日ROI": "D3-ROI",
    "7日ROI": "D7-ROI",
    "14日ROI": "D14-ROI",
    "30日ROI": "D30-ROI",
    "后续ROI": "累计付费roi",
    "总付费人数": "付费累计人数",
    "总付费人数成本": "总付费人数成本",
    "总付费次数": "总付费次数-XY",
    "总付费次数成本": "总付费次数成本-XY",
    "D0付费次数": "首日付费次数-XY",
    "D0付费次数成本": "首日付费次数成本-XY",
    "CPI": "安装成本.",
    "单次注册人数费用": "注册成本",
    "CTR": "CTR",
    "CVR": "CVR",
    "付费率": "付费率",
    "CPC（点击成本）": "CPC",
    "CPM": "CPM",
    "次日留存": "Retention rate 1 days on-period appsflyer",
    "3日留存": "Retention rate 3 days on-period appsflyer",
    "首充": "首日付费金额",
    "累计收入": "累计收入",
    "安装": "激活",
    "展示": "Impressions",
    "点击": "Clicks",
    "注册": "注册人数",
}

TEXT_HEADERS = {"渠道", "模式", "素材类型", "新素材", "编号", "素材方向", "广告系列", "Ad"}
INTEGER_HEADERS = {"总付费人数", "总付费次数", "D0付费次数", "安装", "展示", "点击", "注册"}


def normalize_export_rows(raw_rows: list[dict[str, Any]], target_headers: list[str]):
    rows = []
    issues = []
    mapping = dict(FIELD_MAP)
    for index, raw in enumerate(raw_rows, start=2):
        if not any(str(value or "").strip() for value in raw.values()):
            issues.append({"row": index, "type": "blank_row", "reason": "fully blank"})
            continue
        campaign = str(raw.get("广告系列") or raw.get(FIELD_MAP.get("广告系列", "Campaign")) or "").strip()
        ad = str(raw.get(FIELD_MAP.get("Ad", "Ad")) or "").strip()
        channel = channel_from_ad_and_campaign(ad, campaign)
        mode = mode_from_ad(campaign, channel) or mode_from_ad(ad, channel)
        derived = {
            "渠道": channel,
            "模式": mode,
            "素材类型": _material_type(campaign, ad),
            "新素材": "新素材" if "新素材" in campaign else "旧素材",
            "编号": (re.search(r"^(.*?(?:视频|图片)\d+)", ad)[1] if re.search(r"^(.*?(?:视频|图片)\d+)", ad) else ad[:17]),
            "素材方向": _material_direction(ad) or campaign.split('_', 1)[0] or "未识别",
        }
        row = {}
        for header in target_headers:
            if header in derived:
                value = derived[header]
            else:
                source = FIELD_MAP.get(header, header)
                value = raw.get(header) if raw.get(header) not in (None, "") else raw.get(source)
            if header not in TEXT_HEADERS:
                value = _number(value)
                if header in INTEGER_HEADERS and value is not None:
                    value = int(round(value))
            row[header] = value
        if row.get("单次注册人数费用") is None and _number(row.get("注册")) and _number(row.get("cost")) is not None:
            row["单次注册人数费用"] = _number(row["cost"]) / _number(row["注册"])
        for label in ("渠道", "模式", "素材类型", "素材方向"):
            if label in target_headers and not row.get(label):
                issues.append({"row": index, "type": "unrecognized_label", "field": label})
        rows.append(row)
    return rows, issues, mapping


def should_drop_low_spend_blank_revenue(item: dict[str, Any]):
    return item.get("cost") == 0


def row_key(item: dict[str, Any]):
    return (str(item.get("广告系列") or "").strip(), str(item.get("Ad") or "").strip())


def build_sheet_row(_row_num: int, item: dict[str, Any], target_headers: list[str]):
    return [item.get(header) for header in target_headers]


def write_rows(headers, spreadsheet_token: str, sheet_id: str, row_pairs):
    if not row_pairs:
        return
    for offset in range(0, len(row_pairs), 80):
        chunk = row_pairs[offset : offset + 80]
        start = chunk[0][0]
        end = chunk[-1][0]
        values = [row for _row_num, row in chunk]
        end_col = column_letter(len(values[0]))
        update_values(headers, spreadsheet_token, f"{sheet_id}!A{start}:{end_col}{end}", values)


def apply_template_layout(_headers, _spreadsheet_token: str, _sheet_id: str):
    return None


def apply_quality_highlight(headers, spreadsheet_token: str, _sheet_id: str, _row_nums, hit_ranges):
    if hit_ranges:
        set_styles(
            headers,
            spreadsheet_token,
            [{"ranges": hit_ranges, "style": {"backColor": QUALITY_GREEN, "foreColor": FONT_BLACK, "clean": False}}],
        )


def quality_cell_ranges(*_args, **_kwargs):
    return []


def apply_code_priority_highlight(*_args, **_kwargs):
    return None


def update_pull_note(headers, spreadsheet_token: str, sheet_id: str, pull_time: str, platform: str):
    update_values(headers, spreadsheet_token, f"{sheet_id}!A1:A1", [[f"数据拉取时间：{pull_time}；{platform}"]])


def resolve_spreadsheet_token(_headers):
    raise RuntimeError("A destination token must be configured")


def sort_week_sheets(_headers, _spreadsheet_token: str):
    return None


def ensure_column_capacity(headers, token, sid, needed):
    sheet = next(s for s in query_sheets(headers, token) if s['sheet_id'] == sid)
    current = sheet.get('grid_properties', {}).get('column_count', 0)
    if current < needed:
        _api('POST', f'/open-apis/sheets/v2/spreadsheets/{token}/dimension_range', headers=headers,
             json={'dimension': {'sheetId': sid, 'majorDimension': 'COLUMNS', 'length': needed-current}})


def promote_sheet(headers, token, sid, title, old_id=None):
    """Rename sequentially: Feishu checks all titles against one batch snapshot."""
    if old_id == sid:
        raise ValueError('Staging and previous sheet must be different')
    path = f'/open-apis/sheets/v2/spreadsheets/{token}/sheets_batch_update'

    def rename(sheet_id, new_title):
        return _api('POST', path, headers=headers, json={'requests': [
            {'updateSheet': {'properties': {'sheetId': sheet_id, 'title': new_title}}}
        ]})

    if old_id:
        rename(old_id, '备份-'+uuid.uuid4().hex[:8]+'-'+title)
    try:
        return rename(sid, title)
    except Exception as promotion_error:
        if not old_id:
            raise
        try:
            rename(old_id, title)
        except Exception as restore_error:
            raise RuntimeError(
                f'Sheet promotion failed and previous title could not be restored; '
                f'previous sheet {old_id} remains as backup, staging sheet {sid} is retained. '
                f'Restore failure: {type(restore_error).__name__}: {restore_error}'
            ) from promotion_error
        raise RuntimeError(
            'Sheet promotion failed; previous title restored and staging sheet retained.'
        ) from promotion_error


def verify_rows(headers, token, sid, target_headers, expected):
    values = read_sheet_values(headers, token, sid, end_row=len(expected)+2)
    actual = values[2:]
    if len(actual) != len(expected):
        raise ValueError(f'Readback row count mismatch: expected {len(expected)}, got {len(actual)}')
    for row_index, (values, record) in enumerate(zip(actual, expected), 3):
        for i, field in enumerate(target_headers):
            a = values[i] if i < len(values) else None
            b = record.get(field)
            if a in (None, '') and b in (None, ''):
                continue
            an, bn = _number(a), _number(b)
            if an is not None and bn is not None and math.isclose(an, bn, rel_tol=1e-9, abs_tol=1e-6):
                continue
            if a != b:
                raise ValueError(f'Readback mismatch: row={row_index}, field={field}')
    costs = [_number(r.get('cost')) for r in expected]
    ordered = [v for v in costs if v is not None]
    if ordered != sorted(ordered, reverse=True):
        raise ValueError('Spend is not descending')
    return {'all_cells_match': True, 'sheet_rows_with_ad': len(expected), 'is_cost_desc': True,
            'spend_total': sum(ordered), 'blank_spend_rows': costs.count(None)}


def sorted_sheet_ids(items):
    """Template, summaries, then weeks newest first; month after last week touching it."""
    fixed, reports, other = [], [], []
    pattern = re.compile(r'^(?:(W\d+|M\d+)\s+)?(GP|IOS)\s*[（(](\d{4})[-－](\d{4})[）)]$', re.I)
    for s in sorted(items, key=lambda x:x.get('index',0)):
        m = pattern.fullmatch(s['title'])
        if s['title'] == '模板' or s['title'] in {'GP历史优秀','iOS历史优秀'}:
            fixed.append(s)
        elif m:
            reports.append((s,m))
        else:
            other.append(s)
    fixed.sort(key=lambda s:0 if s['title']=='模板' else 1 if s['title']=='GP历史优秀' else 2)
    weeks = [(s,m) for s,m in reports if not (m[1] or '').upper().startswith('M')]
    months = [(s,m) for s,m in reports if (m[1] or '').upper().startswith('M')]
    def report_key(entry):
        s,m=entry
        end=int(m[4]); start=int(m[3]); end=end+1200 if end<start else end
        return (-end, 0 if m[2].upper()=='GP' else 1)
    weeks.sort(key=report_key)
    remaining=list(months); ordered=[s for s in fixed]
    for i,(s,m) in enumerate(weeks):
        ordered.append(s)
        if i+1<len(weeks) and weeks[i+1][1].group(3,4)==m.group(3,4):
            continue
        for entry in sorted(remaining[:],key=report_key):
            ms,mm=entry;month=int(mm[3][:2]);start_month=int(m[3][:2]);end_month=int(m[4][:2])
            if month in {start_month,end_month}:
                ordered.append(ms);remaining.remove(entry)
    ordered.extend(s for s,m in sorted(remaining,key=report_key));ordered.extend(other)
    return [s['sheet_id'] for s in ordered]


def sort_week_sheets(headers, spreadsheet_token):
    ids=sorted_sheet_ids(query_sheets(headers, spreadsheet_token))
    return _api('POST', f'/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/sheets_batch_update',headers=headers,
                json={'requests':[{'updateSheet':{'properties':{'sheetId':sid,'index':i}}} for i,sid in enumerate(ids)]})
