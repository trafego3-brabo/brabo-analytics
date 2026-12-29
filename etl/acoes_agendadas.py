"""Ações agendadas nos anúncios, executadas pelo scheduler na hora marcada (Brasília).

Uma ação troca o status de um objeto numa hora certa ("pausar o AD304 hoje às 22h"). Cada pedido é um arquivo
`config/acoes/*.json`:

    {"descricao": "...", "executar_em": "2026-11-05T22:00",
     "acoes": [{"plataforma": "meta", "id": "120248677678120014", "nome": "AD304 ...", "status": "PAUSED"}]}

- Facebook (Meta): anúncio, conjunto ou campanha por `id`; status PAUSED/ACTIVE.
- Google: só CAMPANHA, nunca VIDEO (VIDEO não aceita mutação por API). Status PAUSED/ENABLED. Duas formas:
  `{"plataforma": "google", "conta": "6482320788", "id": "<campanha>", "nome": "<nome exato>", "status": ...}`
  (o nome é conferido antes de mexer), ou, só para PAUSED, por trecho do nome:
  `{"plataforma": "google", "conta": "...", "campanhas_com": ["[captação]", "[PI-JAN-27]"], "status": "PAUSED"}`
  — pausa as campanhas ENABLED cujo nome tem TODOS os trechos, inclusive as criadas depois do pedido
  (renovações). Grupos e anúncios não mudam: pausar a campanha basta para parar a veiculação, e reativar a
  campanha volta a veicular o que já estava ativo dentro dela.

Como na verba diária, os arquivos vêm da `main` do repositório (pedido novo vale sem redeploy) e, se o download
falhar, da imagem. O job roda a cada 5 min e executa o arquivo quando `executar_em` já passou há no máximo
JANELA_MIN minutos: um restart no meio da janela ainda executa, e um arquivo velho nunca re-executa (não desfaz
quem mexeu à mão depois). Dentro da janela, um arquivo só roda uma vez por processo.

Status não cascateia: o arquivo lista o nível que se quer mudar. A regra antiga "nada automático no Google" (PI-NOV-26)
era sobre assets gerados automaticamente; status de campanha Demand Gen pela API foi pedido pelo Michel em 29/12/26.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PASTA_IMAGEM = RAIZ / "config" / "acoes"
JANELA_MIN = 30
MAX_ACOES = 300
BRASILIA = dt.timezone(dt.timedelta(hours=-3))
STATUS_VALIDOS = ("PAUSED", "ACTIVE")
STATUS_GOOGLE = ("PAUSED", "ENABLED")
ID_META = re.compile(r"^\d{10,20}$")
ID_GOOGLE = re.compile(r"^\d{6,20}$")
CONTA_GOOGLE = re.compile(r"^\d{10}$")

_executados: set[str] = set()


def ler_pedido(caminho: Path) -> dict:
    """Valida o formato. Erro vira ValueError com o motivo; nada é chamado na plataforma antes disso."""
    p = json.loads(caminho.read_text(encoding="utf-8"))
    try:
        quando = dt.datetime.fromisoformat(p["executar_em"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"executar_em ausente ou inválido ({e})") from None
    if quando.tzinfo is None:
        quando = quando.replace(tzinfo=BRASILIA)
    acoes = p.get("acoes")
    if not isinstance(acoes, list) or not acoes:
        raise ValueError("lista 'acoes' vazia")
    if len(acoes) > MAX_ACOES:
        raise ValueError(f"{len(acoes)} ações; o limite é {MAX_ACOES}")
    for a in acoes:
        plataforma = a.get("plataforma")
        if plataforma == "meta":
            if not ID_META.match(str(a.get("id", ""))):
                raise ValueError(f"id inválido: {a.get('id')!r}")
            if a.get("status") not in STATUS_VALIDOS:
                raise ValueError(f"status inválido: {a.get('status')!r}")
        elif plataforma == "google":
            _validar_google(a)
        else:
            raise ValueError(f"plataforma {plataforma!r} não suportada (meta ou google)")
    return {**p, "executar_em": quando}


def _validar_google(a: dict) -> None:
    if not CONTA_GOOGLE.match(str(a.get("conta", ""))):
        raise ValueError(f"conta Google inválida: {a.get('conta')!r}")
    if a.get("status") not in STATUS_GOOGLE:
        raise ValueError(f"status Google inválido: {a.get('status')!r} (PAUSED ou ENABLED)")
    trechos = a.get("campanhas_com")
    if trechos is not None:
        if "id" in a:
            raise ValueError("use 'id' ou 'campanhas_com', não os dois")
        if a["status"] != "PAUSED":
            raise ValueError("'campanhas_com' só pausa; para ativar, liste a campanha por id e nome")
        if (not isinstance(trechos, list) or not trechos
                or not all(isinstance(t, str) and len(t.strip()) >= 3 for t in trechos)):
            raise ValueError("'campanhas_com' precisa de trechos de nome com 3+ caracteres")
        return
    if not ID_GOOGLE.match(str(a.get("id", ""))):
        raise ValueError(f"id de campanha Google inválido: {a.get('id')!r}")
    if not str(a.get("nome", "")).strip():
        raise ValueError("campanha Google por id precisa do 'nome' exato (conferido antes de mexer)")


def pedidos_na_janela(pasta: Path, agora: dt.datetime) -> tuple[list[tuple[Path, dict]], list[str]]:
    """(pedidos para executar agora, problemas). Pedido da janela que não valida vira problema."""
    rodar, problemas = [], []
    for f in sorted(pasta.glob("*.json")):
        try:
            bruto = json.loads(f.read_text(encoding="utf-8"))
            quando = dt.datetime.fromisoformat(bruto["executar_em"])
            if quando.tzinfo is None:
                quando = quando.replace(tzinfo=BRASILIA)
        except (ValueError, OSError, KeyError, TypeError):
            continue  # ilegível: não dá para saber se é da janela; os da janela têm que ler
        if not (quando <= agora < quando + dt.timedelta(minutes=JANELA_MIN)):
            continue
        try:
            rodar.append((f, ler_pedido(f)))
        except ValueError as e:
            problemas.append(f"{f.name}: pedido inválido ({e})")
    return rodar, problemas


def _campanhas_google(google, conta: str) -> dict[str, dict]:
    """{id: {"nome", "status", "tipo"}} das campanhas não removidas da conta."""
    linhas = google.buscar(conta, "SELECT campaign.id, campaign.name, campaign.status, "
                                  "campaign.advertising_channel_type FROM campaign WHERE campaign.status != 'REMOVED'")
    return {str(r["campaign"]["id"]): {"nome": r["campaign"]["name"], "status": r["campaign"]["status"],
                                       "tipo": r["campaign"].get("advertisingChannelType")} for r in linhas}


def executar_google(acoes: list[dict], google=None) -> tuple[list[str], int]:
    """Aplica as ações do Google (status de campanha) e relê. Devolve (falhas, campanhas pedidas)."""
    if google is None:
        if str(RAIZ) not in sys.path:
            sys.path.insert(0, str(RAIZ))
        from scripts.ads.google import Google
        google = Google()
    falhas, alvos = [], []  # alvos: (conta, id, nome, status)
    for a in acoes:
        conta = str(a["conta"])
        try:
            campanhas = _campanhas_google(google, conta)
        except Exception as e:  # noqa: BLE001
            falhas.append(f"google {conta}: leitura das campanhas falhou ({e})")
            continue
        if a.get("campanhas_com") is not None:
            trechos = [t.lower() for t in a["campanhas_com"]]
            achadas = [(cid, c) for cid, c in campanhas.items()
                       if all(t in c["nome"].lower() for t in trechos) and c["status"] == "ENABLED"]
            for cid, c in achadas:
                if c["tipo"] == "VIDEO":
                    falhas.append(f"{cid} {c['nome']}: campanha VIDEO não muda pela API (pausar à mão)")
                else:
                    alvos.append((conta, cid, c["nome"], a["status"]))
            continue
        cid, c = str(a["id"]), campanhas.get(str(a["id"]))
        if c is None:
            falhas.append(f"{cid} {a['nome']}: campanha não encontrada na conta {conta}")
        elif c["nome"] != a["nome"]:
            falhas.append(f"{cid}: nome na conta é {c['nome']!r}, pedido {a['nome']!r} — não mexi")
        elif c["tipo"] == "VIDEO":
            falhas.append(f"{cid} {c['nome']}: campanha VIDEO não muda pela API")
        elif c["status"] != a["status"]:
            alvos.append((conta, cid, c["nome"], a["status"]))
    for conta, cid, nome, status in alvos:
        try:
            google.mutar(conta, "campaigns", [{"update": {"resourceName": f"customers/{conta}/campaigns/{cid}",
                                                          "status": status}, "updateMask": "status"}])
        except Exception as e:  # noqa: BLE001 — uma campanha com erro não impede as outras
            falhas.append(f"{cid} {nome}: {e}")
    relidas: dict[str, dict] = {}
    for conta in {a[0] for a in alvos}:
        try:
            relidas.update(_campanhas_google(google, conta))
        except Exception as e:  # noqa: BLE001
            falhas.append(f"google {conta}: releitura falhou ({e})")
    for conta, cid, nome, status in alvos:
        lido = (relidas.get(cid) or {}).get("status")
        if relidas and lido != status:
            falhas.append(f"{cid} {nome}: status lido {lido}, pedido {status}")
    return list(dict.fromkeys(falhas)), len(alvos)


def executar(pedido: dict, meta=None, google=None) -> list[str]:
    """Aplica cada ação e relê o status. Devolve as falhas (vazio = tudo certo)."""
    acoes_meta = [a for a in pedido["acoes"] if a["plataforma"] == "meta"]
    acoes_google = [a for a in pedido["acoes"] if a["plataforma"] == "google"]
    falhas = []
    if acoes_google:
        falhas += executar_google(acoes_google, google)[0]
    if not acoes_meta:
        return falhas
    if meta is None:
        if str(RAIZ) not in sys.path:
            sys.path.insert(0, str(RAIZ))
        from scripts.ads.meta import Meta
        meta = Meta()
    for a in acoes_meta:
        try:
            meta.post(a["id"], status=a["status"])
        except Exception as e:  # noqa: BLE001 — uma ação com erro não impede as outras
            falhas.append(f"{a['id']} {a.get('nome', '')}: {e}")
    for a in acoes_meta:
        try:
            lido = meta.get(a["id"], fields="status")["status"]
        except Exception as e:  # noqa: BLE001
            falhas.append(f"{a['id']} {a.get('nome', '')}: releitura falhou ({e})")
            continue
        if lido != a["status"]:
            falhas.append(f"{a['id']} {a.get('nome', '')}: status lido {lido}, pedido {a['status']}")
    return list(dict.fromkeys(falhas))


def rodar_acoes(agora: dt.datetime | None = None, baixar: bool = True, get=None, meta=None, google=None) -> dict:
    """Executa os pedidos cuja hora chegou. Devolve {fonte, executados, falhas}."""
    from verba_diaria import _http_get, baixar_planos

    agora = agora or dt.datetime.now(BRASILIA)
    falhas, executados, fonte = [], [], "main"
    with tempfile.TemporaryDirectory() as tmp:
        pasta = PASTA_IMAGEM
        if baixar:
            try:
                baixar_planos(Path(tmp), get or _http_get, pasta_repo="config/acoes")
                pasta = Path(tmp)
            except Exception as e:  # noqa: BLE001 — sem rede/GitHub, cai para a imagem
                fonte = f"imagem (download falhou: {e})"
        else:
            fonte = "imagem"
        pedidos, problemas = pedidos_na_janela(pasta, agora) if pasta.is_dir() else ([], [])
        falhas.extend(problemas)
        for f, pedido in pedidos:
            if f.name in _executados:
                continue
            _executados.add(f.name)
            erros = executar(pedido, meta, google)
            executados.append(f"{f.name}: {len(pedido['acoes']) - len(erros)}/{len(pedido['acoes'])} ok")
            falhas.extend(f"{f.name}: {e}" for e in erros)
    return {"fonte": fonte, "executados": executados, "falhas": falhas}
