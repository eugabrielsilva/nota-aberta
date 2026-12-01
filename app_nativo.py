"""Login do app de iPhone (Capacitor) da Nota Aberta: o mesmo protocolo do app do James (infra/genesis-ferramentas/worker.js,
"login do app de iPhone"), para o código nativo ser o mesmo nos dois apps.

O Google recusa login dentro de WebView (disallowed_useragent), e o cookie da janela segura do iOS
(ASWebAuthenticationSession) não é o do WebView do app. Então:

1. o app abre `/entrar/google?app=<desafio>` na janela segura (desafio = sha256 base64url de um verificador que só o app
   tem, como no PKCE); o servidor guarda o desafio num cookie assinado;
2. na volta do Google, em vez de gravar a sessão ali, manda para `<esquema>://entrar?t=<bilhete>`, onde o esquema é o
   host ao contrário (reforma.genesisinnovation.io -> io.genesisinnovation.reforma, registrado no Info.plist do app);
3. o WebView do app abre `/app/entrar?t=<bilhete>&v=<verificador>`, que só então vira o cookie de sessão de sempre.

Quem pegar o bilhete (outro app com o mesmo esquema, um log) não entra sem o verificador, e o bilhete vence em 120 s.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re

BILHETE_S = 120
DESAFIO = re.compile(r"^[\w-]{43}$")  # sha256 em base64url sem "=": 43 caracteres
VOLTA = "/app/entrar"


def esquema(host: str) -> str:
    return ".".join(reversed(str(host).lower().split(".")))


def _assinar(segredo: bytes, texto: str) -> str:
    return hmac.new(segredo, texto.encode(), hashlib.sha256).hexdigest()


def selar_desafio(segredo: bytes, desafio: str) -> str | None:
    """Valor do cookie que leva o desafio até a volta do Google; None se o desafio não tem a forma de um sha256."""
    if not DESAFIO.fullmatch(desafio or ""):
        return None
    return f"{desafio}.{_assinar(segredo, 'app|' + desafio)}"


def abrir_desafio(segredo: bytes, valor: str) -> str | None:
    desafio, _, sig = (valor or "").partition(".")
    if not DESAFIO.fullmatch(desafio) or not hmac.compare_digest(sig, _assinar(segredo, "app|" + desafio)):
        return None
    return desafio


def bilhete(segredo: bytes, usuario_id: str, desafio: str, agora: float) -> str:
    exp = int(agora) + BILHETE_S
    return f"{usuario_id}.{desafio}.{exp}.{_assinar(segredo, f'appbilhete|{usuario_id}|{desafio}|{exp}')}"


def trocar(segredo: bytes, valor: str, verificador: str, agora: float) -> str | None:
    """O id do usuário, ou None: bilhete vencido, forjado ou verificador que não bate com o desafio."""
    p = (valor or "").split(".")
    if len(p) != 4 or not DESAFIO.fullmatch(verificador or ""):
        return None
    uid, desafio, exp, sig = p
    if not re.fullmatch(r"[\w-]{1,60}", uid) or not DESAFIO.fullmatch(desafio) or not exp.isdigit() or int(exp) <= agora:
        return None
    if not hmac.compare_digest(sig, _assinar(segredo, f"appbilhete|{uid}|{desafio}|{exp}")):
        return None
    calculado = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
    return uid if hmac.compare_digest(calculado, desafio) else None
