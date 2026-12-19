"""沪铜连续合约的新浪行情，金额单位为人民币元。"""
from __future__ import annotations

from datetime import datetime
from http.client import HTTPException
import json
import math
from pathlib import Path
import re
import tempfile
from urllib.request import Request, urlopen

from core.runtime_paths import runtime_dir


QUOTE_URL = "https://hq.sinajs.cn/list=nf_CU0"
_MAX_BYTES = 8192


def parse_copper_quote(packet: str) -> dict:
    match = re.fullmatch(r'\s*var\s+hq_str_nf_CU0\s*=\s*"([^"\r\n]+)"\s*;?\s*', packet)
    fields = match[1].split(",") if match else []
    if len(fields) < 18 or not re.fullmatch(r"[0-9]{6}", fields[1]):
        raise ValueError("沪铜行情格式无效")
    stamp = datetime.strptime(f"{fields[17]} {fields[1]}", "%Y-%m-%d %H%M%S")
    opening, high, low, latest, previous = (float(fields[i]) for i in (2, 3, 4, 8, 10))
    return _quote(fields[0], opening, high, low, latest, previous, stamp)


def _quote(name, opening, high, low, latest, previous, stamp, *, cached=False):
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        raise ValueError("沪铜合约名称无效")
    prices = (opening, high, low, latest, previous)
    if not all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in prices) or previous == 0:
        raise ValueError("沪铜报价无效")
    price = latest or previous
    change = price - previous
    percent = change / previous * 100
    if not math.isfinite(percent):
        raise ValueError("沪铜涨跌幅无效")
    return {
        "name": name.strip(), "price": price, "price_kg": round(price / 1000, 2),
        "open": opening, "high": high, "low": low, "previous": previous, "change": change, "change_pct": percent,
        "updated_at": stamp.isoformat(sep=" "), "cached": cached,
    }


def fetch_copper_quote() -> dict | None:
    cache = runtime_dir() / "copper_quote.json"
    request = Request(QUOTE_URL, headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(request, timeout=4) as response:
            data = response.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise ValueError("沪铜行情过长")
        packet = data.decode("gb18030")
        quote = parse_copper_quote(packet)
    except (OSError, HTTPException, ValueError):
        try:
            with cache.open("rb") as source:
                stored = source.read(_MAX_BYTES + 1)
            if len(stored) > _MAX_BYTES:
                return None
            record = json.loads(stored)
            stamp = datetime.strptime(record["updated_at"], "%Y-%m-%d %H:%M:%S")
            return _quote(record["name"], record["open"], record["high"], record["low"],
                          record["price"], record["previous"], stamp, cached=True)
        except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
            return None

    temp_path = None
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=cache.parent, encoding="utf-8", delete=False) as temp:
            temp_path = Path(temp.name)
            json.dump(quote, temp, ensure_ascii=False)
        temp_path.replace(cache)
    except OSError:
        pass  # A read-only workspace can still display the live quote.
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return quote


def copper_easter_egg(quote: dict | None) -> str:
    if quote is None:
        return "铜价暂时查不到，先画图调机，稍后再点。"
    prefix = "按上次缓存行情，" if quote["cached"] else ""
    change = quote["change_pct"]
    if change >= 1:
        return prefix + "铜价涨得快，今天的铜排线头也值得收好。"
    if change > 0:
        return prefix + "铜价抬了抬头，给客户报价前再看一眼铜排。"
    if change <= -1:
        return prefix + "铜价降温了，备料清单可以拿出来重新算算。"
    if change < 0:
        return prefix + "铜价松了口气，今天的备料报价也轻了一点。"
    return prefix + "铜价原地待机，正好安心画图调机。"
