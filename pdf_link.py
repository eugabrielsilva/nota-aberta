"""Link assinado do PDF de uma nota (DANFSe da NFS-e, DANFE da NF-e), para agente e pessoa baixarem sem login.

Pedido de cliente (30/11/2026): o `emitir_nfse` e o `listar_notas` do MCP devolviam a chave da nota mas não o PDF, e o
DANFSe só saía entrando no painel, nota por nota. Agora cada nota emitida leva `pdf_url`:

    <base>/conta/pdf/<tipo>/<nota_id>?ate=<unix>&ass=<hmac>

- `ass` = HMAC-SHA256 do segredo de sessão que o servidor já tem (`NOTA_SEGREDO_SESSAO`), sobre tipo, empresa, nota e
  validade, com o prefixo `pdflink|` para a assinatura não servir em outro lugar que use o mesmo segredo (sessão, app);
- presa àquela nota DAQUELA empresa: trocar a nota ou o tipo no link invalida a assinatura;
- vence em `VALIDADE_S` (7 dias); o agente pega um novo chamando `listar_notas` de novo;
- serve só o PDF, nunca o XML (o XML tem dados que o PDF não mostra e continua atrás do login);
- trocar `NOTA_SEGREDO_SESSAO` invalida todos os links já entregues (é a forma de revogar em massa).
"""
from __future__ import annotations

import hashlib
import hmac
import re

VALIDADE_S = 7 * 24 * 3600
TIPOS = ("nfse", "nfe")
ROTA = "/conta/pdf/"
ID = re.compile(r"^[A-Za-z0-9_-]{1,60}$")


def _assinar(segredo: bytes, tipo: str, empresa_id: str, nota_id: str, ate: int) -> str:
    return hmac.new(segredo, f"pdflink|{tipo}|{empresa_id}|{nota_id}|{ate}".encode(), hashlib.sha256).hexdigest()


def link(base: str, segredo: bytes, tipo: str, empresa_id: str, nota_id: str, agora: float) -> dict:
    """{"pdf_url", "pdf_url_vence"}: o link e quando ele vence (unix, em segundos)."""
    if tipo not in TIPOS:
        raise ValueError(f"tipo de nota desconhecido: {tipo}")
    ate = int(agora) + VALIDADE_S
    return {"pdf_url": f"{base.rstrip('/')}{ROTA}{tipo}/{nota_id}?ate={ate}&ass={_assinar(segredo, tipo, empresa_id, nota_id, ate)}",
            "pdf_url_vence": ate}


def conferir(segredo: bytes, tipo: str, empresa_id: str, nota_id: str, ate: str, ass: str, agora: float) -> str:
    """"ok", "vencido" ou "invalido". A validade só é olhada depois da assinatura: um `ate` forjado nunca diz "vencido"."""
    if tipo not in TIPOS or not ID.fullmatch(nota_id or "") or not str(ate).isdigit() or not re.fullmatch(r"[0-9a-f]{64}", ass or ""):
        return "invalido"
    if not hmac.compare_digest(ass, _assinar(segredo, tipo, empresa_id, nota_id, int(ate))):
        return "invalido"
    return "ok" if int(ate) > agora else "vencido"
