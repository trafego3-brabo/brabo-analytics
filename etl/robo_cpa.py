"""Robô de CPA desejado do Google (captação), em MODO SUGESTÃO: calcula e avisa no Google Chat, não altera nada.

Regra de origem: `CPA-4` (REGRAS_DECISAO no brabo-brain, diretriz do Murilo de 29/12/26). Quatro rodadas por dia:
    manha 08h30 · meio_dia 11h30 · noite 18h30 · madrugada 23h30
Nas três primeiras, cada grupo é comparado com o CPA da própria campanha: abaixo sobe 7%, acima baixa 8%. Às 23h30,
se ninguém mexeu em CPA alvo desde as 22h30, a sugestão é baixar 20% em todos (o limite do dia segura em 15%).

Travas nossas, além da regra (valores em aberto, para o time validar): ver as constantes abaixo e LIMITES.

Este módulo só recebe a função de LEITURA do Google (`buscar`). Não importar mutação aqui: a aplicação automática é
outra etapa, com aprovação própria. Desligar sem deploy de código: ROBO_CPA_DESLIGADO=1 no scheduler.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
BRASILIA = dt.timezone(dt.timedelta(hours=-3))
logger = logging.getLogger("etl.robo_cpa")

RODADAS = {"manha": (8, 30), "meio_dia": (11, 30), "noite": (18, 30), "madrugada": (23, 30)}
SO_BAIXA = {"manha", "noite"}   # subir antes do horário mais caro (18h–20h) ou com o CPL alto de manhã: não sugerir
PASSO_SOBE, PASSO_BAIXA, CORTE_MADRUGADA = 0.07, 0.08, 0.20   # CPA-4
FAIXA_NEUTRA = 0.05             # até 5% de distância do CPA da campanha conta como igual
LIMITE_DIA = 0.15               # variação máxima do alvo no dia, somando todas as mexidas
MIN_CONVERSOES = 15
DESCANSO = dt.timedelta(hours=2)
# (piso, teto) do CPA desejado por produto, em R$. PROPOSTA a validar: sai da faixa praticada em 2026.
LIMITES = {"PI": (4.0, 9.0), "PBB": (3.5, 9.0), "PBC": (3.5, 9.0), "PES": (8.0, 20.0)}
LANCAMENTO = re.compile(r"\[((PI|PBB|PBC|PES)-[A-Z]{3}-\d{2})\]")
MAX_CHAT = 3800                 # o Google Chat recusa mensagem acima de 4.096 caracteres


@dataclass
class Grupo:
    id: str
    nome: str
    campanha_id: str
    campanha: str
    alvo: float
    custo: float = 0.0
    conv: float = 0.0


@dataclass
class Mudanca:
    quando: dt.datetime
    quem: str
    tipo: str                   # "cpa" | "verba"
    campanha_id: str
    grupo_id: str = ""          # vazio = alvo da campanha
    antes: float | None = None


@dataclass
class Decisao:
    grupo: Grupo
    acao: str                   # "baixar" | "subir" | "manter"
    novo: float
    motivo: str
    cpa: float | None = None
    cpa_campanha: float | None = None


@dataclass
class Resultado:
    rodada: str
    conta: str
    decisoes: list[Decisao] = field(default_factory=list)
    aviso: str = ""


def grupo_de_comparacao(grupo_id: str) -> bool:
    """1 em cada 3 grupos fica sem mexer, sempre os mesmos, para medir se o robô ajuda."""
    return int(hashlib.sha256(str(grupo_id).encode()).hexdigest(), 16) % 3 == 0


def _reais(micros) -> float | None:
    return int(micros) / 1e6 if micros not in (None, "", 0, "0") else None


def janela(rodada: str, agora: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    """Horas fechadas que contam para o CPA. De manhã, desde as 18h de ontem; nas outras, desde a 0h de hoje."""
    fim = agora.replace(minute=0, second=0, microsecond=0)
    zero = fim.replace(hour=0)
    return (zero - dt.timedelta(hours=6) if rodada == "manha" else zero), fim


def decidir(rodada: str, grupos: list[Grupo], mudancas: list[Mudanca], agora: dt.datetime) -> tuple[list[Decisao], str]:
    """Aplica a CPA-4 e as travas. Devolve (decisões, aviso da rodada). Não fala com nenhuma plataforma."""
    if rodada == "madrugada":
        desde = agora - dt.timedelta(hours=1)
        feitas = [m for m in mudancas if m.tipo == "cpa" and m.quando >= desde]
        if feitas:
            quem = ", ".join(sorted({m.quem for m in feitas}))
            return [], f"Nada a sugerir: já houve mudança de CPA desejado na última hora ({quem})."

    soma = defaultdict(lambda: [0.0, 0.0])
    for g in grupos:
        soma[g.campanha_id][0] += g.custo
        soma[g.campanha_id][1] += g.conv
    zero = agora.replace(hour=0, minute=0, second=0, microsecond=0)
    recente = agora - DESCANSO
    saida = []
    for g in grupos:
        custo_c, conv_c = soma[g.campanha_id]
        cpa_c = custo_c / conv_c if conv_c else None
        cpa = g.custo / g.conv if g.conv else None

        def manter(motivo):
            saida.append(Decisao(g, "manter", g.alvo, motivo, cpa, cpa_c))

        lanc = LANCAMENTO.search(g.campanha)
        if not lanc:
            manter("lançamento sem piso e teto definidos")
            continue
        piso, teto = LIMITES[lanc.group(2)]
        if grupo_de_comparacao(g.id):
            manter("grupo de comparação")
            continue
        if any(m.tipo == "verba" and m.campanha_id == g.campanha_id and m.quando >= recente for m in mudancas):
            manter("verba da campanha mudou há menos de 2h")
            continue
        do_grupo = [m for m in mudancas if m.tipo == "cpa" and m.campanha_id == g.campanha_id
                    and m.grupo_id in ("", g.id)]
        if any(m.quando >= recente for m in do_grupo):
            manter("CPA desejado mudou há menos de 2h")
            continue
        if g.conv < MIN_CONVERSOES:
            manter(f"menos de {MIN_CONVERSOES} conversões")
            continue

        if rodada == "madrugada":
            fator, motivo = 1 - CORTE_MADRUGADA, "freio da madrugada"
        else:
            dist = cpa / cpa_c - 1
            if abs(dist) <= FAIXA_NEUTRA:
                manter("perto do CPA da campanha")
                continue
            if dist > 0:
                fator, motivo = 1 - PASSO_BAIXA, f"{dist:.0%} acima da campanha"
            elif rodada in SO_BAIXA:
                manter(f"{-dist:.0%} abaixo da campanha; a CPA-4 pede subir, trava de horário segura")
                continue
            else:
                fator, motivo = 1 + PASSO_SOBE, f"{-dist:.0%} abaixo da campanha"

        # O limite do dia conta a partir do alvo que valia à 0h: é o "antes" da primeira mudança de hoje.
        hoje = sorted((m for m in do_grupo if m.quando >= zero and m.grupo_id == g.id and m.antes),
                      key=lambda m: m.quando)
        base = hoje[0].antes if hoje else g.alvo
        novo = g.alvo * fator
        if fator < 1:
            limite = max(base * (1 - LIMITE_DIA), piso)
            if novo < limite:
                novo, motivo = limite, motivo + "; segurado pelo limite do dia ou piso"
            novo = round(novo, 2)
            if novo >= g.alvo:
                manter("já no limite do dia ou no piso")
                continue
        else:
            limite = min(base * (1 + LIMITE_DIA), teto)
            if novo > limite:
                novo, motivo = limite, motivo + "; segurado pelo limite do dia ou teto"
            novo = round(novo, 2)
            if novo <= g.alvo:
                manter("já no limite do dia ou no teto")
                continue
        saida.append(Decisao(g, "baixar" if fator < 1 else "subir", novo, motivo, cpa, cpa_c))
    return saida, ""


# ------------------------------------------------------------------ leitura do Google
FILTRO = ("campaign.status = 'ENABLED' AND campaign.advertising_channel_type = 'DEMAND_GEN' "
          "AND campaign.bidding_strategy_type = 'TARGET_CPA' AND campaign.name LIKE '%captação%'")


def ler_grupos(buscar, conta: str, ini: dt.datetime, fim: dt.datetime) -> list[Grupo]:
    grupos = {}
    for x in buscar(conta, "SELECT campaign.id, campaign.name, ad_group.id, ad_group.name, "
                           f"ad_group.effective_target_cpa_micros FROM ad_group WHERE {FILTRO} "
                           "AND ad_group.status = 'ENABLED'"):
        a, c = x["adGroup"], x["campaign"]
        alvo = _reais(a.get("effectiveTargetCpaMicros"))
        if alvo:
            grupos[a["id"]] = Grupo(a["id"], a["name"], c["id"], c["name"], alvo)
    if not grupos:
        return []
    for x in buscar(conta, "SELECT campaign.id, ad_group.id, segments.date, segments.hour, metrics.cost_micros, "
                           f"metrics.conversions FROM ad_group WHERE {FILTRO} AND ad_group.status = 'ENABLED' "
                           f"AND segments.date BETWEEN '{ini:%Y-%m-%d}' AND '{fim:%Y-%m-%d}'"):
        g = grupos.get(x["adGroup"]["id"])
        seg, m = x["segments"], x["metrics"]
        hora = dt.datetime.fromisoformat(seg["date"]).replace(hour=int(seg.get("hour", 0)), tzinfo=BRASILIA)
        if g and ini <= hora < fim:
            g.custo += int(m.get("costMicros", 0)) / 1e6
            g.conv += float(m.get("conversions", 0))
    return list(grupos.values())


def ler_mudancas(buscar, conta: str, agora: dt.datetime) -> list[Mudanca]:
    amanha = agora + dt.timedelta(days=1)
    ontem = agora - dt.timedelta(days=1)
    saida = []
    for x in buscar(conta, "SELECT change_event.change_date_time, change_event.user_email, "
                           "change_event.change_resource_type, change_event.changed_fields, "
                           "change_event.old_resource, change_event.ad_group, campaign.id FROM change_event "
                           f"WHERE change_event.change_date_time BETWEEN '{ontem:%Y-%m-%d}' AND '{amanha:%Y-%m-%d}' "
                           "AND change_event.change_resource_type IN ('CAMPAIGN', 'AD_GROUP', 'CAMPAIGN_BUDGET') "
                           "ORDER BY change_event.change_date_time LIMIT 10000"):
        e = x["changeEvent"]
        campos = e.get("changedFields", "").replace("_", "").lower()
        tipo = "cpa" if "targetcpa" in campos else "verba" if "amountmicros" in campos else None
        if not tipo:
            continue
        antigo = (e.get("oldResource") or {}).get("adGroup") or {}
        saida.append(Mudanca(
            dt.datetime.fromisoformat(e["changeDateTime"][:19]).replace(tzinfo=BRASILIA),
            e.get("userEmail", "?").split("@")[0], tipo, x.get("campaign", {}).get("id", ""),
            e.get("adGroup", "").split("/")[-1], _reais(antigo.get("targetCpaMicros"))))
    return saida


# ------------------------------------------------------------------ mensagem
def _rs(v: float | None) -> str:
    return "—" if v is None else f"R$ {v:.2f}".replace(".", ",")


def montar_mensagem(res: Resultado, agora: dt.datetime) -> str:
    h, m = RODADAS[res.rodada]
    linhas = [f"*Robô de CPA (Google) — sugestão das {h}h{m:02d}* · {agora:%d/%m} · conta {res.conta}",
              "_Nada foi alterado. Alguém do time precisa aprovar e aplicar._"]
    if res.aviso:
        return "\n".join([*linhas, res.aviso])
    mexer = [d for d in res.decisoes if d.acao != "manter"]
    if not mexer:
        linhas.append("Nenhum grupo para mexer nesta rodada.")
    por_campanha = defaultdict(list)
    for d in mexer:
        por_campanha[(d.grupo.campanha_id, d.grupo.campanha, d.cpa_campanha)].append(d)
    for (cid, nome, cpa_c), ds in por_campanha.items():
        linhas.append(f"\n*{nome}* `{cid}` · CPA {_rs(cpa_c)}")
        for d in sorted(ds, key=lambda d: -d.grupo.custo):
            linhas.append(f"• {d.acao.upper()} {d.grupo.nome} `{d.grupo.id}`: {_rs(d.grupo.alvo)} → *{_rs(d.novo)}* "
                          f"(CPA {_rs(d.cpa)}, {d.motivo})")
    motivos = defaultdict(int)
    for d in res.decisoes:
        if d.acao == "manter":
            motivos[re.sub(r"^\d+% ", "", d.motivo)] += 1
    if motivos:
        linhas.append("\n*Sem mexer:* " + "; ".join(f"{n} {k}" for k, n in sorted(motivos.items(), key=lambda i: -i[1])))
    linhas.append("\nCPA informado pelo Google, não o do cadastro real. Regra CPA-4.")
    return "\n".join(linhas)


def partes(texto: str, limite: int = MAX_CHAT) -> list[str]:
    """Quebra em linhas inteiras para caber no limite do Google Chat."""
    saida, atual = [], ""
    for linha in texto.split("\n"):
        if atual and len(atual) + len(linha) + 1 > limite:
            saida.append(atual)
            atual = linha
        else:
            atual = f"{atual}\n{linha}" if atual else linha
    return [*saida, atual] if atual else saida


def enviar_chat(texto: str) -> bool:
    url = os.environ.get("GOOGLE_CHAT_WEBHOOK_URL_ROBO_CPA")
    if not url:
        logger.warning("GOOGLE_CHAT_WEBHOOK_URL_ROBO_CPA não configurada: sugestão só no log.")
        return False
    import requests
    for p in partes(texto):
        r = requests.post(url, json={"text": p}, timeout=15)
        if r.status_code >= 400:
            # Sem raise_for_status: a mensagem dela traz a URL, que contém a chave do espaço.
            raise RuntimeError(f"Google Chat recusou a sugestão (HTTP {r.status_code})")
    return True


def rodar(rodada: str, agora: dt.datetime | None = None, buscar=None, enviar=enviar_chat) -> list[str]:
    """Uma rodada nas contas de lançamento. Devolve as mensagens (vazio = sem captação no ar ou robô desligado)."""
    if os.environ.get("ROBO_CPA_DESLIGADO") == "1":
        logger.info("Robô de CPA desligado por ROBO_CPA_DESLIGADO.")
        return []
    if str(RAIZ) not in sys.path:
        sys.path.insert(0, str(RAIZ))
    from scripts.ads import padroes as P
    if buscar is None:
        from scripts.ads.google import Google
        buscar = Google().buscar
    agora = agora or dt.datetime.now(BRASILIA)
    ini, fim = janela(rodada, agora)
    mensagens, erros = [], []
    for conta in P.GOOGLE_CONTAS.values():
        try:
            grupos = ler_grupos(buscar, conta, ini, fim)
            if not grupos:
                continue
            ids = {g.campanha_id for g in grupos}
            mudancas = [m for m in ler_mudancas(buscar, conta, agora) if m.campanha_id in ids]
            decisoes, aviso = decidir(rodada, grupos, mudancas, agora)
            texto = montar_mensagem(Resultado(rodada, conta, decisoes, aviso), agora)
            mensagens.append(texto)
            enviar(texto)
        except Exception as e:  # noqa: BLE001 — uma conta com erro não impede a outra
            erros.append(f"conta {conta}: {e}")
    if erros:
        raise RuntimeError("; ".join(erros))
    return mensagens


if __name__ == "__main__":
    # Prévia no terminal: python etl/robo_cpa.py meio_dia   (não envia ao Chat)
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2 or sys.argv[1] not in RODADAS:
        raise SystemExit(f"uso: python etl/robo_cpa.py {{{'|'.join(RODADAS)}}}")
    print("\n\n".join(rodar(sys.argv[1], enviar=lambda t: False)) or "Nenhuma captação no ar.")
