"""Verba diária de campanha no TikTok Ads (Marketing API v1.3), no mesmo contrato de Meta e Google.

Só lê e altera o orçamento diário de campanha com verba na campanha (CBO, BUDGET_MODE_DAY) e manual.
Campanha Smart+ usa outros endpoints e é recusada. Usado por scripts/ads/verba.py.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

API_BASE = "https://business-api.tiktok.com/open_api/v1.3"
VERBA_MINIMA_CENTAVOS = 5000  # piso da casa: abaixo de R$ 50/dia é tratado como erro de digitação


class TikTok:
    def __init__(self, token: str | None = None):
        self._token = token or os.environ.get("TIKTOK_ACCESS_TOKEN", "")
        if not self._token:
            raise ValueError("TIKTOK_ACCESS_TOKEN ausente")

    def _chamar(self, metodo: str, caminho: str, **kw) -> dict:
        r = requests.request(metodo, API_BASE + caminho, headers={"Access-Token": self._token}, timeout=60, **kw)
        r.raise_for_status()
        corpo = r.json()
        if corpo.get("code") != 0:
            raise RuntimeError(f"TikTok {corpo.get('code')}: {corpo.get('message')}")
        return corpo.get("data") or {}

    def _campanha(self, conta: str, campanha_id: str) -> dict:
        lista = self._chamar("GET", "/campaign/get/", params={
            "advertiser_id": conta, "filtering": json.dumps({"campaign_ids": [campanha_id]})}).get("list") or []
        if len(lista) != 1:
            raise ValueError("Campanha TikTok não encontrada na conta")
        return lista[0]

    def _gravar(self, conta: str, campanha_id: str, reais: float) -> None:
        self._chamar("POST", "/campaign/update/", json={
            "advertiser_id": conta, "campaign_id": campanha_id, "budget": reais})

    def ler_verba(self, plano: dict, alvo: int) -> int:
        from scripts.ads.verba import centavos
        conta = str(plano.get("conta", ""))
        if not re.fullmatch(r"[0-9]+", conta) or alvo < VERBA_MINIMA_CENTAVOS:
            raise ValueError("Conta TikTok ausente ou verba abaixo do mínimo")
        r = self._campanha(conta, plano["id"])
        if (str(r.get("campaign_id")) != plano["id"] or str(r.get("advertiser_id")) != conta
                or r.get("campaign_name") != plano["nome"]):
            raise ValueError("Identidade da campanha TikTok divergente")
        if r.get("campaign_automation_type") != "MANUAL" or r.get("is_smart_performance_campaign"):
            raise ValueError("Campanha TikTok Smart+ não é suportada")
        if r.get("budget_mode") != "BUDGET_MODE_DAY" or not r.get("budget_optimize_on"):
            raise ValueError("Campanha TikTok sem orçamento diário próprio")
        if r.get("operation_status") not in ("ENABLE", "DISABLE"):
            raise ValueError("Status TikTok inesperado")
        if plano.get("status", r["operation_status"]) != r["operation_status"]:
            raise ValueError("Status TikTok mudou")
        plano["status"] = r["operation_status"]
        return centavos(r["budget"])

    def definir_verba_diaria(self, conta: str, campanha_id: str, reais: float, *, plano: dict, antes: int) -> None:
        from scripts.ads.verba import centavos
        alvo = centavos(reais)
        if (campanha_id != plano["id"] or conta != plano["conta"] or alvo != centavos(plano["valor"])
                or self.ler_verba(plano, alvo) != antes):
            raise ValueError("Base TikTok alterada. Refaça a prévia.")
        self._gravar(conta, campanha_id, reais)
        time.sleep(4)
        if self.ler_verba(plano, alvo) != alvo:
            raise RuntimeError("TikTok não confirmou a verba")
