"""Secure KIS (Korea Investment & Securities) Open API Client (Production REST).
- Reads credentials ONLY from environment variables: KIS_APP_KEY, KIS_APP_SECRET.
- Never hardcodes, returns, logs, or writes API keys or access tokens.
- Server-side only (GitHub Actions). Never call directly from frontend index.html.
- Official base URL: https://openapi.koreainvestment.com:9443
- Verified TR IDs:
    - OAuth2 Token       : POST /oauth2/tokenP
    - 현재가 시세         : GET  /uapi/domestic-stock/v1/quotations/inquire-price (FHKST01010100)
    - 체결/체결강도       : GET  /uapi/domestic-stock/v1/quotations/inquire-ccnl (FHKST01010300)
    - 투자자별 매매동향   : GET  /uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily (FHPTJ04160001)
    - 프로그램매매(일별)  : GET  /uapi/domestic-stock/v1/quotations/program-trade-by-stock-daily (FHPPG04650201)
    - 일자별 시세(폴백)   : GET  /uapi/domestic-stock/v1/quotations/inquire-daily-price (FHKST01010400)
    - 당일 분봉 조회      : GET  /uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice (FHKST03010200)
"""
from __future__ import annotations

import os
import time
from typing import Any

try:
    import requests
except ImportError:
    requests = None

BASE_URL = "https://openapi.koreainvestment.com:9443"


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def _to_int(val: Any) -> int | None:
    f = _to_float(val)
    return int(round(f)) if f is not None else None


class KISClient:
    """Rate-limited, single-token-cached KIS Open API read-only client."""

    def __init__(
        self,
        app_key: str | None = None,
        app_secret: str | None = None,
        min_interval_sec: float = 0.12,
        timeout_sec: float = 10.0,
        max_retries: int = 2,
    ):
        self._app_key = (app_key if app_key is not None else os.getenv("KIS_APP_KEY", "")).strip()
        self._app_secret = (app_secret if app_secret is not None else os.getenv("KIS_APP_SECRET", "")).strip()
        self.min_interval_sec = min_interval_sec
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self._token: str | None = None
        self._token_expires_at: float = 0.0
        self._last_call_ts: float = 0.0
        self._session = requests.Session() if requests is not None else None

    @property
    def configured(self) -> bool:
        return bool(self._app_key and self._app_secret and self._session is not None)

    def _throttle(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_call_ts
        if elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)
        self._last_call_ts = time.monotonic()

    def ensure_token(self) -> bool:
        """Issue OAuth2 token once per run and cache in memory only."""
        if not self.configured:
            return False
        if self._token and time.time() < self._token_expires_at - 60:
            return True
        url = f"{BASE_URL}/oauth2/tokenP"
        payload = {
            "grant_type": "client_credentials",
            "appkey": self._app_key,
            "appsecret": self._app_secret,
        }
        try:
            self._throttle()
            res = self._session.post(
                url,
                json=payload,
                headers={"content-type": "application/json; charset=UTF-8"},
                timeout=self.timeout_sec,
            )
            if res.status_code != 200:
                print(f"KIS auth HTTP {res.status_code} (fallback enabled)")
                return False
            data = res.json()
            tok = data.get("access_token")
            if not tok:
                print("KIS auth failed: missing access_token (fallback enabled)")
                return False
            expires_in = int(data.get("expires_in", 86400))
            self._token = tok
            self._token_expires_at = time.time() + expires_in
            print("KIS OAuth2 token issued (in-memory cache active; secret redacted).")
            return True
        except Exception as e:
            print(f"KIS auth exception: {type(e).__name__} (fallback enabled)")
            return False

    def _get(self, path: str, tr_id: str, params: dict[str, str]) -> dict[str, Any] | None:
        if not self.ensure_token():
            return None
        headers = {
            "content-type": "application/json; charset=UTF-8",
            "authorization": f"Bearer {self._token}",
            "appkey": self._app_key,
            "appsecret": self._app_secret,
            "tr_id": tr_id,
            "custtype": "P",
        }
        url = f"{BASE_URL}{path}"
        for attempt in range(self.max_retries + 1):
            try:
                self._throttle()
                res = self._session.get(url, headers=headers, params=params, timeout=self.timeout_sec)
                if res.status_code == 429 or res.status_code >= 500:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                if res.status_code != 200:
                    return None
                data = res.json()
                if str(data.get("rt_cd", "0")) != "0":
                    return None
                return data
            except Exception:
                if attempt < self.max_retries:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                return None
        return None

    def get_price(self, code: str) -> dict[str, Any] | None:
        """FHKST01010100: 현재가 / 등락률 / 누적 거래량 / 누적 거래대금."""
        data = self._get(
            "/uapi/domestic-stock/v1/quotations/inquire-price",
            "FHKST01010100",
            {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
        )
        out = (data or {}).get("output")
        if not isinstance(out, dict):
            return None
        return {
            "tr_id": "FHKST01010100",
            "price": _to_float(out.get("stck_prpr")),
            "chg_pct": _to_float(out.get("prdy_ctrt")),
            "volume": _to_int(out.get("acml_vol")),
            "tval": _to_int(out.get("acml_tr_pbmn")),
        }

    def get_ccnl_power(self, code: str) -> dict[str, Any] | None:
        """FHKST01010300: 당일 체결강도 (tday_rltv)."""
        data = self._get(
            "/uapi/domestic-stock/v1/quotations/inquire-ccnl",
            "FHKST01010300",
            {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
        )
        rows = (data or {}).get("output")
        if not isinstance(rows, list) or not rows:
            return None
        first = rows[0]
        return {
            "tr_id": "FHKST01010300",
            "strength_pct": _to_float(first.get("tday_rltv")),
            "time": str(first.get("stck_cntg_hour") or ""),
        }

    def get_investor_daily(self, code: str, yyyymmdd: str) -> dict[str, Any] | None:
        """FHPTJ04160001: 종목별 투자자매매동향(일별). Fallback: FHKST01010400(외국인만)."""
        data = self._get(
            "/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily",
            "FHPTJ04160001",
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": code,
                "FID_INPUT_DATE_1": yyyymmdd,
                "FID_ORG_ADJ_PRC": "",
                "FID_ETC_CLS_CODE": "",
            },
        )
        rows = (data or {}).get("output2") or (data or {}).get("output")
        if isinstance(rows, list) and rows:
            r = rows[0]
            return {
                "tr_id": "FHPTJ04160001",
                "date": str(r.get("stck_bsop_date") or yyyymmdd),
                "frgn_ntby_qty": _to_int(r.get("frgn_ntby_qty")),
                "orgn_ntby_qty": _to_int(r.get("orgn_ntby_qty")),
                "prsn_ntby_qty": _to_int(r.get("prsn_ntby_qty")),
            }
        # Fallback: inquire-daily-price (foreign net buy qty only)
        fb = self._get(
            "/uapi/domestic-stock/v1/quotations/inquire-daily-price",
            "FHKST01010400",
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": code,
                "FID_PERIOD_DIV_CODE": "D",
                "FID_ORG_ADJ_PRC": "0",
            },
        )
        frows = (fb or {}).get("output")
        if isinstance(frows, list) and frows:
            r = frows[0]
            return {
                "tr_id": "FHKST01010400",
                "date": str(r.get("stck_bsop_date") or ""),
                "frgn_ntby_qty": _to_int(r.get("frgn_ntby_qty")),
                "orgn_ntby_qty": None,
                "prsn_ntby_qty": None,
            }
        return None

    def get_program_daily(self, code: str, yyyymmdd: str) -> dict[str, Any] | None:
        """FHPPG04650201: 종목별 프로그램매매추이(일별). Never double-count with foreign net buy!"""
        data = self._get(
            "/uapi/domestic-stock/v1/quotations/program-trade-by-stock-daily",
            "FHPPG04650201",
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": code,
                "FID_INPUT_DATE_1": yyyymmdd,
            },
        )
        rows = (data or {}).get("output")
        if not isinstance(rows, list) or not rows:
            return None
        r = rows[0]
        return {
            "tr_id": "FHPPG04650201",
            "date": str(r.get("stck_bsop_date") or yyyymmdd),
            "pgtr_ntby_qty": _to_int(r.get("whol_smtn_ntby_qty") or r.get("ntby_qty")),
        }

    def fetch_kr_snapshot(self, code: str, yyyymmdd: str) -> dict[str, Any]:
        """Collect all verified read-only domestic snapshot fields safely."""
        price = self.get_price(code)
        ccnl = self.get_ccnl_power(code)
        inv = self.get_investor_daily(code, yyyymmdd)
        prog = self.get_program_daily(code, yyyymmdd)
        return {
            "price": price,
            "ccnl": ccnl,
            "investor": inv,
            "program": prog,
            "note": "외국인 순매수와 프로그램 순매수는 중복 합산 금지",
        }
