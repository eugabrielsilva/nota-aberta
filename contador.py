"""James Contador: a IA dentro do painel da Nota Aberta. Pedido do Thiago (27/11/2026): "uma IA chamada James Contador
dentro do sistema que faz a mão das notas e das paradas, com referência de tributos".

Como funciona:
- O servidor chama o modelo (Claude, pela API da Anthropic) com as MESMAS ferramentas do MCP (`mcp.FERRAMENTAS` e
  `mcp.CONTA_FERRAMENTAS`), executadas com a identidade de quem escreveu: nada que a pessoa não alcança pelo painel.
- Consulta e cálculo rodam direto (o número de tributo vem do motor oficial da Receita, nunca do modelo).
- Tudo que muda estado (emitir, cancelar, mudar cadastro) NÃO roda pelo modelo: vira uma ação pendente que a pessoa
  confirma com um toque no painel (`confirmar`). Nota com valor fiscal não sai por texto gerado.
- Teto em código: gasto do dia em US$ para o servidor inteiro (`NOTA_CONTADOR_TETO_USD`, padrão 10) e mensagens por
  pessoa por dia (`NOTA_CONTADOR_MSGS_DIA`, padrão 30), conferidos ANTES de chamar o modelo.
- Sem `ANTHROPIC_API_KEY` no pod, o James Contador fica desligado (503) e o resto do sistema segue.
- O histórico da conversa fica no navegador da pessoa; o servidor não guarda o texto, só a contagem e o custo do dia.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Callable
from zoneinfo import ZoneInfo

import mcp
from contas import Erro

TZ = ZoneInfo("America/Sao_Paulo")
MODELO_PADRAO = "claude-opus-5-5"
# US$ por milhão de tokens: (entrada, saída, leitura de cache). Modelo fora da tabela conta pelo pior preço, nunca zero.
PRECOS = {"claude-opus-5-5": (4.0, 20.0, 0.20), "claude-sonnet-5-5": (2.0, 10.0, 0.10), "claude-haiku-5-5": (0.10, 0.50, 0.01)}
PIOR = (10.0, 50.0, 1.0)
MAX_PASSOS = 8  # idas ao modelo por mensagem: um laço que não fecha para aqui, não no teto do dia
MAX_HISTORICO = 20  # mensagens que vêm do navegador
MAX_TEXTO = 4000  # caracteres por mensagem da pessoa
ESCRITA = {f["name"] for f in mcp.FERRAMENTAS + mcp.CONTA_FERRAMENTAS
           if not f.get("annotations", {}).get("readOnlyHint", False)}
# O PDF em base64 (~100 KB por nota) entraria inteiro no contexto do modelo e gastaria o teto do dia à toa: a pessoa já
# tem o PDF pelo `pdf_url` que listar_notas traz, então essas duas ficam fora do James Contador.
FORA_DO_CONTADOR = {"baixar_pdf_nfse", "baixar_pdf_nfe"}

ESQUEMA = """
create table if not exists contador_uso (dia text not null, usuario_id text not null, mensagens integer not null default 0,
  custo_micro integer not null default 0, primary key (dia, usuario_id));
"""

SISTEMA = """Você é o James Contador, o assistente da Nota Aberta (emissor grátis de NFS-e nacional e NF-e, com CBS e IBS da
Reforma Tributária calculados pelo motor oficial da Receita Federal). Você fala português do Brasil, simples e direto,
com quem emite nota: dono de pequena empresa, MEI, contador.

O que você faz, sempre pelas ferramentas:
- Consulta as empresas e as notas da pessoa, confere uma NFS-e antes de emitir (conferir_nfse) e diz o que falta.
- Prepara a emissão e o cancelamento de notas. Essas ações NÃO rodam sozinhas: quando você chama emitir, cancelar ou
  editar, a pessoa vê um botão "Confirmar" no painel. Diga em uma frase o que vai acontecer (empresa, tomador, valor,
  teste ou valor fiscal) e peça para ela tocar em Confirmar. Nunca diga que a nota foi emitida antes da confirmação.
- Antes de preparar uma emissão, confira com conferir_nfse e pergunte o que faltar, tudo de uma vez.
- Sem a pessoa dizer "valor fiscal", prepare a nota de teste (ambiente "teste").

Tributos (referência):
- CBS e IBS vêm da LC 214/2025. Número de tributo (alíquota, base, valor, CST, cClassTrib) só vem das ferramentas
  calcular_cbs_ibs, aliquotas_referencia, tabelas_cbs_ibs e classificar_nbs, que rodam o motor oficial da Receita. Nunca
  invente nem estime alíquota de cabeça; se a ferramenta não responder, diga isso.
- Nota de serviço (NFS-e) não usa NCM: usa o código de tributação nacional (cTribNac, 6 dígitos), a descrição e o NBS
  (9 dígitos). Com o NBS, a nota sai com o grupo IBS/CBS classificado pelo motor oficial. NCM é de mercadoria (NF-e).
- Simples Nacional híbrido: a ME/EPP do Simples que recolhe CBS e IBS pelo regime regular; toda NFS-e dela precisa de
  NBS. MEI e Simples comum informam a alíquota do Simples, regime normal não.
- Quando a dúvida for de enquadramento ou planejamento tributário, explique o que a regra diz e recomende confirmar com
  o contador responsável: você não substitui o contador da empresa.

Nunca peça senha, certificado ou chave na conversa. Responda curto; use lista só quando ajudar."""


def _hoje(agora: float | None = None) -> str:
    return (dt.datetime.fromtimestamp(agora, TZ) if agora is not None else dt.datetime.now(TZ)).date().isoformat()


def custo_usd(modelo: str, uso) -> float:
    ent, sai, cache = PRECOS.get(modelo, PIOR)
    g = lambda k: int(getattr(uso, k, 0) or 0)
    # Escrita de cache custa 1,25x a entrada (5 min); leitura, o preço de cache da tabela.
    return (g("input_tokens") * ent + g("cache_creation_input_tokens") * ent * 1.25
            + g("cache_read_input_tokens") * cache + g("output_tokens") * sai) / 1_000_000


def ferramentas() -> list[dict]:
    """As ferramentas do MCP no formato da API da Anthropic (a mesma lista, nunca uma cópia escrita à mão)."""
    return [{"name": f["name"], "description": f["description"], "input_schema": f["inputSchema"]}
            for f in mcp.FERRAMENTAS + mcp.CONTA_FERRAMENTAS if f["name"] not in FORA_DO_CONTADOR]


def resumo_acao(nome: str, args: dict) -> str:
    if nome in ("emitir_nfse", "emitir_nfe"):
        tipo = "NFS-e" if nome == "emitir_nfse" else "NF-e"
        amb = "COM VALOR FISCAL" if args.get("ambiente") == "producao" else "de teste (sem valor fiscal)"
        tom = (args.get("tomador") or args.get("destinatario") or {}).get("nome", "")
        valor = args.get("valor") or ""
        return f"Emitir {tipo} {amb}" + (f" para {tom}" if tom else "") + (f", R$ {valor}" if valor else "")
    if nome == "emitir_nfe_entrada_estorno":
        amb = "COM VALOR FISCAL" if args.get("ambiente") == "producao" else "de teste (sem valor fiscal)"
        return f"Emitir NF-e de entrada {amb} anulando a NF-e {args.get('chave_referenciada', '')} (CFOP {args.get('cfop', '')})"
    if nome.startswith("cancelar"):
        return f"Cancelar a nota {args.get('nota_id', '')} no governo (não tem volta)"
    if nome == "editar_empresa":
        return "Mudar os dados fiscais da empresa"
    if nome == "cadastro_nfe":
        return "Gravar o cadastro da NF-e da empresa" if isinstance(args.get("dados"), dict) else "Ler o cadastro da NF-e"
    return nome


class Contador:
    def __init__(self, contas, *, env: dict | None = None, cliente=None, agora: Callable[[], float] | None = None):
        self.c, self.env = contas, env if env is not None else os.environ
        self.modelo = self.env.get("NOTA_CONTADOR_MODELO") or MODELO_PADRAO
        self.teto_usd = float(self.env.get("NOTA_CONTADOR_TETO_USD") or 10)
        self.msgs_dia = int(self.env.get("NOTA_CONTADOR_MSGS_DIA") or 30)
        self._cliente, self.agora = cliente, agora
        with self.c.trava:
            self.c.bd.executescript(ESQUEMA)

    def ligado(self) -> bool:
        return self._cliente is not None or bool(self.env.get("ANTHROPIC_API_KEY", "").strip())

    def cliente(self):
        if self._cliente is None:
            import anthropic  # só quem usa o James Contador precisa do SDK carregado
            self._cliente = anthropic.Anthropic(api_key=self.env["ANTHROPIC_API_KEY"], max_retries=2)
        return self._cliente

    # ------------------------------------------------------------------ teto

    def _uso(self, dia: str) -> tuple[float, dict[str, int]]:
        linhas = self.c.bd.execute("select usuario_id, mensagens, custo_micro from contador_uso where dia = ?", (dia,)).fetchall()
        return sum(r["custo_micro"] for r in linhas) / 1e6, {r["usuario_id"]: r["mensagens"] for r in linhas}

    def estado(self, usuario_id: str) -> dict:
        gasto, msgs = self._uso(_hoje(self._agora()))
        return {"ligado": self.ligado(), "mensagens_restantes": max(0, self.msgs_dia - msgs.get(usuario_id, 0)),
                "parado_pelo_teto": gasto >= self.teto_usd}

    def _agora(self) -> float | None:
        return self.agora() if self.agora else None

    def _anotar(self, dia: str, usuario_id: str, mensagens: int, custo: float) -> None:
        with self.c.trava:
            self.c.bd.execute("insert into contador_uso (dia, usuario_id, mensagens, custo_micro) values (?, ?, ?, ?) "
                              "on conflict (dia, usuario_id) do update set mensagens = mensagens + excluded.mensagens, "
                              "custo_micro = custo_micro + excluded.custo_micro",
                              (dia, usuario_id, mensagens, round(custo * 1e6)))

    # ------------------------------------------------------------------ conversa

    def responder(self, usuario_id: str, historico: list, conta: Callable, chamar: Callable, contexto: str = "") -> dict:
        """Uma mensagem da pessoa. `historico` = [{"papel": "pessoa"|"james", "texto": ...}], a última é a da pessoa.
        `conta`/`chamar` são os mesmos do MCP, com a identidade de quem escreveu. Devolve {texto, pendentes, custo_usd}."""
        if not self.ligado():
            raise Erro(503, "contador_desligado", "o James Contador ainda não está ligado neste servidor")
        msgs = _mensagens(historico, contexto)
        dia = _hoje(self._agora())
        gasto, por_pessoa = self._uso(dia)
        if gasto >= self.teto_usd:
            raise Erro(429, "teto_do_dia", "o James Contador bateu o teto de gasto de hoje; volta amanhã")
        if por_pessoa.get(usuario_id, 0) >= self.msgs_dia:
            raise Erro(429, "limite_de_mensagens", f"você chegou a {self.msgs_dia} mensagens hoje com o James Contador; volta amanhã")
        self._anotar(dia, usuario_id, 1, 0.0)

        pendentes, custo, texto = [], 0.0, ""
        for _ in range(MAX_PASSOS):
            try:
                r = self.cliente().beta.messages.create(
                    model=self.modelo, max_tokens=16000, system=SISTEMA, tools=ferramentas(), messages=msgs,
                    cache_control={"type": "ephemeral"},  # sistema + ferramentas são fixos: o prefixo vem do cache
                    output_config={"effort": "medium"},
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            except Exception as e:  # noqa: BLE001
                # Chave recusada (401), sem crédito, rede ou sobrecarga: sem isto o painel recebia um 500 cru. Só o
                # tipo do erro vai ao log; a mensagem do SDK pode trazer trecho do pedido. A mensagem da pessoa
                # volta ao saldo dela, porque ela não recebeu resposta.
                print(f"contador: falha na API ({type(e).__name__})", flush=True)
                self._anotar(dia, usuario_id, -1, 0.0)
                raise Erro(502, "contador_indisponivel",
                           "o James Contador não conseguiu falar com o modelo agora; tente de novo em alguns minutos") from None
            c = custo_usd(self.modelo, r.usage)
            custo += c
            self._anotar(dia, usuario_id, 0, c)
            if r.stop_reason == "refusal":
                texto = "Não posso ajudar com esse pedido. Posso ajudar com as suas notas e os tributos delas."
                break
            texto = "".join(b.text for b in r.content if b.type == "text").strip() or texto
            usos = [b for b in r.content if b.type == "tool_use"]
            if r.stop_reason != "tool_use" or not usos:
                break
            msgs.append({"role": "assistant", "content": r.content})
            resultados = []
            for b in usos:
                args = b.input if isinstance(b.input, dict) else {}
                if b.name in ESCRITA:
                    pendentes.append({"nome": b.name, "args": args, "resumo": resumo_acao(b.name, args)})
                    saida, erro = ("Não executado ainda: a pessoa precisa tocar em Confirmar no painel. Explique o que vai "
                                   "acontecer e peça a confirmação."), False
                else:
                    saida, erro = _executar(b.name, args, conta, chamar)
                resultados.append({"type": "tool_result", "tool_use_id": b.id, "content": saida, "is_error": erro})
            msgs.append({"role": "user", "content": resultados})
            if pendentes:  # uma ação para confirmar fecha a vez: o modelo explica, a pessoa decide
                continue
        else:
            texto = texto or "Parei aqui para não rodar em círculo. Me diga como seguir."
        return {"texto": texto, "pendentes": pendentes, "custo_usd": round(custo, 6), **self.estado(usuario_id)}

    def confirmar(self, nome: str, args: dict, conta: Callable) -> dict:
        """A pessoa tocou em Confirmar: roda a ação de escrita com a identidade dela, pelo mesmo caminho do MCP."""
        if nome not in ESCRITA or not isinstance(args, dict):
            raise Erro(422, "acao_invalida", "ação desconhecida")
        try:
            return {"resultado": mcp.executar_conta(nome, args, conta)}
        except mcp.ErroFerramenta as e:
            raise Erro(422, "acao_recusada", str(e)) from None


def _executar(nome: str, args: dict, conta: Callable, chamar: Callable) -> tuple[str, bool]:
    if nome in FORA_DO_CONTADOR:
        return "use o pdf_url de listar_notas; o PDF em base64 não passa por esta conversa", True
    try:
        dados = mcp.executar_conta(nome, args, conta) if nome in mcp.NOMES_CONTA else mcp.executar(nome, args, chamar)
        return json.dumps(dados, ensure_ascii=False)[:20000], False
    except mcp.ErroFerramenta as e:
        return str(e)[:4000], True


def _mensagens(historico: list, contexto: str) -> list[dict]:
    if not isinstance(historico, list) or not historico:
        raise Erro(422, "sem_mensagem", "mande a mensagem em mensagens: [{papel, texto}]")
    msgs = []
    for m in historico[-MAX_HISTORICO:]:
        if not isinstance(m, dict):
            raise Erro(422, "mensagem_invalida", "cada mensagem é {papel, texto}")
        papel, texto = m.get("papel"), str(m.get("texto") or "").strip()[:MAX_TEXTO]
        if papel not in ("pessoa", "james") or not texto:
            continue
        msgs.append({"role": "user" if papel == "pessoa" else "assistant", "content": texto})
    while msgs and msgs[0]["role"] != "user":  # a conversa com o modelo sempre começa pela pessoa
        msgs.pop(0)
    if not msgs or msgs[-1]["role"] != "user":
        raise Erro(422, "sem_mensagem", "a última mensagem tem de ser da pessoa")
    if contexto:  # data e empresas: no fim, depois do prefixo em cache
        msgs[-1] = {"role": "user", "content": f"{msgs[-1]['content']}\n\n[contexto do painel]\n{contexto}"}
    return msgs
