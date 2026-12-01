// Painel da conta. Toda escrita leva o cabeçalho X-Nota (o servidor recusa sem ele: CSRF).
// O certificado vai em base64 direto para /conta/empresas/<id>/certificado e não fica em nenhum lugar do navegador.
//
// Desenho de 30/11/2026 (ordem do Thiago, depois do telefone com a contadora da Farias & Xerez): a entrada é a lista dos
// clientes; cada cliente tem a página dele (#empresa/<id>[/<aba>]) e a empresa que emite fica fixa ali. Não existe mais
// seletor de empresa no formulário: era por ele que o certificado da MARIA caía no quadro da R CUNHA.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const brl = (v) => Number(v).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
const pct = (a) => `${Number(a).toLocaleString("pt-BR", { maximumFractionDigits: 2 })}%`;
const dig = (v) => String(v || "").replace(/\D/g, "");
const data = (iso) => String(iso || "").slice(0, 10).split("-").reverse().join("/");
const ESTADOS = { emitida: "Emitida", recusada: "Recusada", desconhecida: "Aguardando o governo", pendente: "Pendente", cancelada: "Cancelada" };
const REGIMES = { simples: "Simples Nacional", mei: "MEI", normal: "Regime normal" };
const ABAS = ["emitir", "notas", "dados", "certificado"];

function fmtDoc(v) {
  const d = dig(v);
  if (d.length === 14) return d.replace(/^(\d{2})(\d{3})(\d{3})(\d{4})(\d{2})$/, "$1.$2.$3/$4-$5");
  if (d.length === 11) return d.replace(/^(\d{3})(\d{3})(\d{3})(\d{2})$/, "$1.$2.$3-$4");
  return d;
}

async function api(metodo, caminho, corpo) {
  const r = await fetch(caminho, { method: metodo, credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Nota": "1" }, body: corpo ? JSON.stringify(corpo) : undefined });
  const dados = await r.json().catch(() => ({}));
  if (!r.ok && r.status !== 202) throw Object.assign(new Error(dados?.erro?.mensagem || `erro ${r.status}`), { status: r.status, codigo: dados?.erro?.codigo });
  return dados;
}

let EU = null;      // /conta/eu
let EMP = null;     // a empresa da página aberta (null = lista)
let AVISO = "";     // recado para mostrar no topo da próxima página de cliente (ex.: "esse certificado é da MARIA")

// ================================================================ campos: limpar, vazio x preenchido, erro no campo

// Todo campo de texto ganha um × para apagar (a contadora não achou como). O × some sozinho com o campo vazio pelo CSS
// (:placeholder-shown), por isso todo campo precisa de placeholder, nem que seja um espaço.
const SEM_LIMPAR = new Set(["file", "checkbox", "radio", "hidden", "date", "search", "submit", "button"]);
function enfeitar(raiz = document) {
  for (const inp of $$("input", raiz)) {
    if (SEM_LIMPAR.has(inp.type) || inp.readOnly || inp.closest(".campo") || inp.closest(".itens-nfe")) continue;
    if (!inp.placeholder) inp.placeholder = " ";
    const caixa = document.createElement("span");
    caixa.className = "campo";
    inp.replaceWith(caixa);
    caixa.append(inp);
    const b = document.createElement("button");
    b.type = "button"; b.className = "limpar"; b.textContent = "×"; b.tabIndex = -1;
    b.setAttribute("aria-label", "Apagar este campo");
    b.onclick = () => {
      inp.value = "";
      inp.dispatchEvent(new Event("input", { bubbles: true })); inp.dispatchEvent(new Event("change", { bubbles: true }));
      inp.focus();
    };
    caixa.append(b);
  }
}

let idErro = 0;
function erroCampo(inp, msg) {
  const ancora = inp.closest(".campo") || inp;
  let el = ancora.nextElementSibling?.classList.contains("erro-campo") ? ancora.nextElementSibling : null;
  if (!msg) { inp.removeAttribute("aria-invalid"); inp.removeAttribute("aria-errormessage"); el?.remove(); return; }
  if (!el) { el = document.createElement("span"); el.className = "erro-campo"; el.id = `erro-campo-${++idErro}`; ancora.after(el); }
  el.textContent = msg;
  inp.setAttribute("aria-invalid", "true"); inp.setAttribute("aria-errormessage", el.id);
}
// Campo marcado em vermelho volta ao normal quando a pessoa digita nele.
document.addEventListener("input", (ev) => {
  const t = ev.target;
  if (t.matches?.('[aria-invalid="true"]') && t.name !== "doc" && t.value.trim()) erroCampo(t, "");
});

function obrigatoriosOk(form) {
  let primeiro = null;
  for (const el of $$("[required]", form)) {
    if (el.disabled || el.closest("[hidden]") || el.type === "radio") continue;
    const vazio = el.type === "file" ? !el.files.length : !String(el.value).trim();
    if (vazio) { erroCampo(el, "Preencha este campo."); primeiro ||= el; }
  }
  if (primeiro) primeiro.focus();
  return !primeiro;
}

// O erro aparece no topo do formulário, em vermelho, e recebe o foco: "não percebeu a mensagem de erro" (30/11).
function mostrarErro(caixa, titulo, erros = []) {
  caixa.innerHTML = `<span class="titulo-erro">${esc(titulo)}</span>` + erros.map((x) =>
    `<p><strong>${esc(String(x.mensagem || "").replace(/^./, (c) => c.toUpperCase()))}</strong>${x.dica ? ` ${esc(x.dica)}` : ""}` +
    `${x.codigo ? `<small>${x.codigo === "entrada" ? "conferido aqui, antes de enviar" : `código do governo: ${esc(x.codigo)}`}</small>` : ""}</p>`).join("");
  caixa.hidden = false;
  caixa.scrollIntoView({ behavior: "smooth", block: "center" });
  caixa.focus({ preventScroll: true });
}
function mostrarOk(caixa, html) { caixa.innerHTML = html; caixa.hidden = false; }
function esconder(...caixas) { for (const c of caixas) if (c) { c.hidden = true; c.textContent = ""; } }

// Confirmação antes do que não tem volta (nota com valor fiscal, apagar certificado): um diálogo que diz o quê, de quem
// e para quem, no lugar do confirm() do navegador, que ninguém lê.
function confirmar({ titulo, html, botao, dica = "" }) {
  const d = $("#confirmar");
  if (typeof d.showModal !== "function") return Promise.resolve(window.confirm(`${titulo}\n\n${html.replace(/<[^>]+>/g, "")}`));
  $("#confirmar-titulo").textContent = titulo; $("#confirmar-texto").innerHTML = html;
  $("#confirmar-sim").textContent = botao; $("#confirmar-dica").textContent = dica; $("#confirmar-dica").hidden = !dica;
  return new Promise((ok) => {
    const fechar = (v) => { d.close(); ok(v); };
    $("#confirmar-sim").onclick = () => fechar(true);
    $("#confirmar-nao").onclick = () => fechar(false);
    d.oncancel = (ev) => { ev.preventDefault(); fechar(false); };
    d.showModal(); $("#confirmar-nao").focus();
  });
}

async function base64Arquivo(arquivo) {
  const bytes = new Uint8Array(await arquivo.arrayBuffer());
  let bin = "";
  for (let i = 0; i < bytes.length; i += 8192) bin += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(bin);
}
for (const inp of $$('.arquivo input[type="file"]')) {
  inp.addEventListener("change", () => {
    $(".arquivo-nome", inp.closest(".arquivo")).textContent = inp.files[0]?.name || "Nenhum arquivo escolhido";
    erroCampo(inp, "");
  });
}

// ================================================================ certificado: estado em palavras

function diasAte(iso) { return Math.floor((new Date(`${iso}T23:59:59`) - new Date()) / 86400000); }
function estadoCert(e) {
  const c = e.certificado;
  if (!c) return { classe: "chip-aviso", texto: "Sem certificado" };
  const dias = diasAte(c.valido_ate);
  if (dias < 0) return { classe: "chip-erro", texto: `Certificado vencido em ${data(c.valido_ate)}` };
  if (dias <= 30) return { classe: "chip-aviso", texto: `Certificado vence em ${dias} dia(s)` };
  return { classe: "chip-ok", texto: `Certificado até ${data(c.valido_ate)}` };
}
const chip = (classe, texto) => `<span class="chip ${classe}">${esc(texto)}</span>`;

// ================================================================ lista de clientes

function lista() {
  const busca = dig($("#busca-clientes").value) || $("#busca-clientes").value.trim().toLowerCase();
  const todas = EU.empresas;
  const vis = todas.filter((e) => !busca || e.cnpj.includes(busca) || e.razao.toLowerCase().includes(busca));
  const notasMes = todas.reduce((s, e) => s + e.notas_no_mes, 0);
  $("#resumo-clientes").textContent = todas.length
    ? `${todas.length} cliente(s) · ${notasMes} nota(s) neste mês` : "Comece pelo certificado A1 do primeiro cliente.";
  $("#busca-caixa").hidden = todas.length < 5;
  $("#clientes").innerHTML = !todas.length
    ? `<div class="vazio"><strong>Nenhum cliente ainda</strong>Toque em "Adicionar cliente pelo certificado" e envie o A1 (.pfx) da empresa.</div>`
    : !vis.length ? '<p class="dica">Nenhum cliente com esse nome ou CNPJ.</p>'
    : vis.map((e) => {
      const c = estadoCert(e);
      return `<a class="cliente" href="#empresa/${esc(e.id)}" data-empresa="${esc(e.id)}">
        <div><div class="cliente-nome">${esc(e.razao)}</div><div class="cliente-doc doc">${esc(fmtDoc(e.cnpj))}</div></div>
        <div class="chips">${chip(c.classe, c.texto)}${e.municipio_ibge ? "" : chip("chip-aviso", "Falta o município")}</div>
        <div class="cliente-pe"><div class="cliente-notas"><strong>${e.notas_no_mes}</strong><span>nota(s) no mês</span></div>
          <span class="cliente-abrir">Abrir →</span></div></a>`;
    }).join("");
}
$("#busca-clientes").addEventListener("input", lista);

function abrirNovo(abrir) {
  const s = $("#novo-cliente"), b = $("#b-novo-cliente");
  s.hidden = !abrir; b.setAttribute("aria-expanded", String(abrir));
  if (abrir) { s.scrollIntoView({ behavior: "smooth", block: "start" }); $('#f-novo-cliente [name="pfx"]').focus(); }
}
$("#b-novo-cliente").onclick = () => abrirNovo($("#novo-cliente").hidden);
$("#b-cancelar-novo").onclick = () => abrirNovo(false);

// A porta de entrada de um cliente é o certificado: o CNPJ e a razão saem dele (contas.adicionar_pelo_certificado), então
// não existe "cliente errado". Depois de guardar, a página daquele cliente abre.
$("#f-novo-cliente").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target, caixa = $(".alerta-erro", f);
  esconder(caixa);
  if (!obrigatoriosOk(f)) return;
  const arquivo = f.pfx.files[0];
  if (arquivo.size > 64 * 1024) { erroCampo(f.pfx, "Esse arquivo é grande demais para ser um certificado A1 (até 64 KB)."); return; }
  const b = $('button[type="submit"]', f); b.disabled = true; b.textContent = "Conferindo o certificado…";
  try {
    const r = await api("POST", "/conta/empresas/pelo-certificado", { pfx_base64: await base64Arquivo(arquivo), senha: f.senha.value,
      municipio_ibge: 0, regime: f.regime.value });
    f.reset(); $(".arquivo-nome", f).textContent = "Nenhum arquivo escolhido"; abrirNovo(false);
    AVISO = r.mensagem;
    await carregar(false);
    irPara(`#empresa/${r.empresa_id}`);
  } catch (err) {
    if (err.codigo === "certificado_recusado") erroCampo(f.pfx, err.message);
    mostrarErro(caixa, "O cliente não foi adicionado", [{ mensagem: err.message }]);
  } finally { b.disabled = false; b.textContent = "Adicionar e abrir o cliente"; }
};

function irPara(hash) {
  if (location.hash === hash) rota(); else location.hash = hash;
}

// ================================================================ rota: #empresa/<id>[/<aba>]

function rota() {
  if (!EU) return;
  const m = location.hash.match(/^#empresa\/(emp_[A-Za-z0-9_-]+)(?:\/([a-z]+))?$/);
  const e = m && EU.empresas.find((x) => x.id === m[1]);
  if (!e) {
    EMP = null;
    $("#vista-empresa").hidden = true; $("#vista-lista").hidden = false;
    document.title = "Seus clientes · Nota Aberta";
    lista();
    return;
  }
  abrirEmpresa(e, ABAS.includes(m[2]) ? m[2] : "");
}
window.addEventListener("hashchange", () => { rota(); window.scrollTo(0, 0); });

function abrirEmpresa(e, aba) {
  const nova = !EMP || EMP.id !== e.id;
  EMP = e;
  $("#vista-lista").hidden = true; $("#vista-empresa").hidden = false;
  document.title = `${e.razao} · Nota Aberta`;
  $("#emp-nome").textContent = e.razao;
  $("#emp-cnpj").textContent = fmtDoc(e.cnpj);
  const c = estadoCert(e);
  $("#emp-chips").innerHTML = chip("chip-neutro", REGIMES[e.regime] || e.regime) + chip(c.classe, c.texto);
  $("#emp-notas").textContent = e.notas_no_mes;
  $("#cert-cnpj").textContent = fmtDoc(e.cnpj);
  const aviso = $("#emp-aviso");
  aviso.hidden = !AVISO; aviso.textContent = AVISO; AVISO = "";
  alertasEmpresa(e);
  // Sem aba no endereço: quem não tem certificado cai direto nele (é a porta de entrada); quem tem, em Emitir.
  aba ||= e.certificado ? "emitir" : "certificado";
  for (const a of $$(".abas [data-aba]")) {
    a.href = `#empresa/${e.id}/${a.dataset.aba}`;
    a.setAttribute("aria-selected", String(a.dataset.aba === aba));
  }
  for (const nome of ABAS) $(`#aba-${nome}`).hidden = nome !== aba;
  if (nova) {
    limparEmissao();
    if (!$("#nfe-itens").children.length) linhaItem();
  }
  dadosFiscais(e); certificadoEstado(e); campoSimples();
  conferirTomador(false);
  if (aba === "notas" || nova) { notas(e.id).catch(() => {}); notasNfe(e.id).catch(() => {}); }
  if (nova) carregarNfe(e.id).catch(() => {});
}

function alertasEmpresa(e) {
  const caixa = $("#emp-alertas"), partes = [];
  if (!e.certificado) partes.push(`<div class="alerta"><p><strong>Falta o certificado A1 deste cliente.</strong> Sem ele a nota não sai.</p>
    <a class="botao secundario" href="#empresa/${esc(e.id)}/certificado">Enviar o certificado</a></div>`);
  else if (diasAte(e.certificado.valido_ate) < 0) partes.push(`<div class="alerta-erro"><span class="titulo-erro">O certificado venceu em ${esc(data(e.certificado.valido_ate))}.</span>
    <p>Peça o A1 novo ao cliente e envie em <a href="#empresa/${esc(e.id)}/certificado">Certificado</a>.</p></div>`);
  if (!e.municipio_ibge) partes.push(`<div class="alerta"><p><strong>Falta o município deste cliente.</strong> Escolha onde a empresa fica para poder emitir.</p>
    <form id="f-municipio" novalidate><label>UF <select name="uf" required><option value="">Carregando…</option></select></label>
      <label>Município <select name="municipio" required disabled><option value="">Escolha a UF</option></select></label>
      <button type="submit" class="secundario">Salvar município</button></form></div>`);
  caixa.innerHTML = partes.join("");
  const f = $("#f-municipio");
  if (!f) return;
  carregarUfs(f.uf, f.municipio);
  f.onsubmit = async (ev) => {
    ev.preventDefault();
    if (!obrigatoriosOk(f)) return;
    try {
      // O mesmo POST do cadastro completa a empresa que nasceu do certificado sem município (contas.cadastrar_empresa).
      await api("POST", "/conta/empresas", { cnpj: e.cnpj, razao: e.razao, municipio_ibge: Number(f.municipio.value), regime: e.regime });
      AVISO = "Município salvo. Já pode emitir."; await carregar();
    } catch (err) { erroCampo(f.municipio, err.message); }
  };
}

// ================================================================ aba Dados fiscais

function dadosFiscais(e) {
  $("#emp-ficha").innerHTML = [["Razão social", e.razao], ["CNPJ", fmtDoc(e.cnpj)], ["Regime", REGIMES[e.regime] || e.regime],
    ["Município (IBGE)", e.municipio_ibge || "falta escolher"]].map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("");
  const ff = $("#f-fiscal");
  ff.inscricao_municipal.value = e.inscricao_municipal || "";
  ff.regime_especial.value = e.regime_especial || "0";
  $("#l-hibrido").hidden = e.regime !== "simples";
  ff.ibscbs_regular.checked = Boolean(e.ibscbs_regular);
}
$("#f-fiscal").onsubmit = async (ev) => {
  ev.preventDefault();
  const ff = ev.target, saida = $("#r-fiscal"), e = EMP;
  try {
    const r = await api("PATCH", `/conta/empresas/${e.id}`,
      { inscricao_municipal: ff.inscricao_municipal.value.trim(), regime_especial: ff.regime_especial.value,
        ...(e.regime === "simples" ? { ibscbs_regular: ff.ibscbs_regular.checked } : {}) });
    Object.assign(e, r);
    ff.inscricao_municipal.value = r.inscricao_municipal; saida.textContent = "Salvo: vale para as próximas notas.";
    campoSimples(); previa();
  } catch (err) { erroCampo(ff.inscricao_municipal, err.message); saida.textContent = ""; }
};

// ================================================================ aba Certificado

function certificadoEstado(e) {
  const c = e.certificado, est = estadoCert(e);
  $("#cert-estado").innerHTML = c ? `<dl class="ficha"><div><dt>Titular</dt><dd>${esc(c.titular)}</dd></div>
      <div><dt>Válido até</dt><dd>${esc(data(c.valido_ate))} ${chip(est.classe, est.texto)}</dd></div>
      <div><dt>Guardado em</dt><dd>${esc(data(c.guardado))}</dd></div></dl>`
    : '<p class="dica">Este cliente ainda não tem certificado. Envie o A1 (.pfx) e a senha: ele fica cifrado no cofre e só serve para assinar as notas desta empresa.</p>';
  $("#b-cert").textContent = c ? "Trocar certificado" : "Guardar certificado";
  $("#b-apagar-cert").hidden = !c;
}
$("#f-cert").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target, caixa = $(".alerta-erro", f), e = EMP;
  esconder(caixa);
  if (!obrigatoriosOk(f)) return;
  const arquivo = f.pfx.files[0];
  if (arquivo.size > 64 * 1024) { erroCampo(f.pfx, "Esse arquivo é grande demais para ser um certificado A1 (até 64 KB)."); return; }
  const b = $("#b-cert"); b.disabled = true;
  try {
    const r = await api("POST", `/conta/empresas/${e.id}/certificado`, { pfx_base64: await base64Arquivo(arquivo), senha: f.senha.value });
    f.reset(); $(".arquivo-nome", f).textContent = "Nenhum arquivo escolhido";
    if (r.acao) {
      // Certificado de OUTRO CNPJ: o servidor guardou na empresa dele, nunca nesta. A página dele abre, com o aviso.
      AVISO = `${r.mensagem} Você está na página dela agora. A ${e.razao} ficou como estava.`;
      await carregar(false); irPara(`#empresa/${r.empresa_id}`); return;
    }
    AVISO = `Certificado guardado, válido até ${data(r.valido_ate)}.`;
    await carregar();
  } catch (err) {
    erroCampo(err.codigo === "certificado_recusado" && /senha/.test(err.message) ? f.senha : f.pfx, err.message);
    mostrarErro(caixa, "O certificado não foi guardado", [{ mensagem: err.message }]);
  } finally { b.disabled = false; }
};
$("#b-apagar-cert").onclick = async () => {
  const e = EMP;
  if (!(await confirmar({ titulo: "Apagar o certificado?", botao: "Apagar certificado",
    html: `O certificado da <strong>${esc(e.razao)}</strong> sai do cofre e as notas dela param até alguém enviar outro.` }))) return;
  await api("DELETE", `/conta/empresas/${e.id}/certificado`);
  AVISO = "Certificado apagado do cofre."; await carregar();
};

// ================================================================ aba Notas emitidas

async function notas(eid) {
  const { notas: lista } = await api("GET", `/conta/empresas/${eid}/notas`);
  if (!EMP || EMP.id !== eid) return;
  $("#notas").innerHTML = lista.length ? `<table class="notas"><thead><tr><th>Quando</th><th>Tomador</th><th class="num">Valor</th><th>Situação</th></tr></thead><tbody>
    ${lista.map((n) => `<tr><td data-rotulo="Quando">${esc(n.criada.slice(0, 16).replace("T", " "))}</td><td data-rotulo="Tomador">${esc(n.tomador || "—")}</td><td class="num" data-rotulo="Valor">${brl(n.valor)}</td>
      <td>${n.producao ? "" : '<span class="etiqueta">teste</span> '}${esc(ESTADOS[n.status] || n.status)}${n.numero_nfse ? ` nº ${esc(n.numero_nfse)}` : ""}${n.status === "emitida" ? ` · <a href="/conta/empresas/${esc(eid)}/notas/${esc(n.id)}/pdf" target="_blank" rel="noopener">PDF</a> · <button type="button" class="secundario mini cancelar-nota" data-n="${esc(n.id)}" data-num="${esc(n.numero_nfse || "")}">Cancelar</button>` : ""}${["emitida", "recusada", "cancelada"].includes(n.status) ? ` · <button type="button" class="secundario mini repetir-nota" data-n="${esc(n.id)}">Repetir</button>` : ""}${n.dps_enviada ? ` · <a href="/conta/empresas/${esc(eid)}/notas/${esc(n.id)}/dps" title="A DPS assinada exatamente como foi ao governo">XML enviado</a>` : ""}${errosHtml(n)}${tributosHtml(n)}</td></tr>`).join("")}
    </tbody></table>` : '<p class="dica">Nenhuma nota de serviço ainda.</p>';
  $$("#notas .cancelar-nota").forEach((b) => { b.onclick = () => cancelar(eid, b.dataset.n, b.dataset.num); });
  $$("#notas .repetir-nota").forEach((b) => { b.onclick = () => repetir(lista.find((x) => x.id === b.dataset.n)); });
}

// Erro da nota em linguagem de gente: o que aconteceu (mensagem já limpa pelo servidor) + o que fazer (dica), com o
// código do governo pequeno no fim, para o suporte. Só para recusada: em nota emitida o erro antigo não interessa.
function errosHtml(n) {
  if (!n.erros.length || n.status !== "recusada") return "";
  return `<div class="erro-nota" role="note">${n.erros.map((x) => `<p><strong>${esc(String(x.mensagem || "").replace(/^./, (c) => c.toUpperCase()))}</strong>${x.dica ? `<span>${esc(x.dica)}</span>` : ""}<small>${x.codigo === "entrada" ? "conferido aqui, antes de enviar" : `código do governo: ${esc(x.codigo)}`}</small></p>`).join("")}</div>`;
}
// O que a Sefin calculou na nota (não o que pedimos): CBS e IBS da Reforma, retenções e líquido.
function tributosHtml(n) {
  const t = n.tributos || {}, r = (v) => brl(Number(v));
  const p = (v) => (v ? ` (${pct(v)})` : "");
  const ibsPct = t.aliquota_ibs_uf || t.aliquota_ibs_mun ? (Number(t.aliquota_ibs_uf) || 0) + (Number(t.aliquota_ibs_mun) || 0) : "";
  const partes = [t.cbs && `CBS ${r(t.cbs)}${p(t.aliquota_cbs)}`, t.ibs && `IBS ${r(t.ibs)}${p(ibsPct)}`,
    t.iss && `ISS ${r(t.iss)}${p(t.aliquota_iss)}`,
    t.retencoes && Number(t.retencoes) > 0 && `retido ${r(t.retencoes)}`, t.liquido && `líquido ${r(t.liquido)}`].filter(Boolean);
  return partes.length ? `<span class="tributos">${esc(partes.join(" · "))}</span>` : "";
}

// Cancelamento é evento no governo e não tem volta: pede motivo (o governo exige 15+ caracteres) e confirma.
async function cancelar(eid, nid, numero) {
  const codigo = prompt("Motivo do cancelamento:\n1 = erro na emissão\n2 = serviço não prestado\n9 = outro", "1");
  if (codigo === null) return;
  if (!["1", "2", "9"].includes(codigo.trim())) { alert("Digite 1, 2 ou 9."); return; }
  const motivo = prompt("Descreva o motivo (15 caracteres ou mais):", "");
  if (motivo === null) return;
  if (motivo.trim().length < 15) { alert("O motivo precisa ter 15 caracteres ou mais."); return; }
  if (!(await confirmar({ titulo: "Cancelar a nota?", botao: "Cancelar no governo",
    html: `Cancelar a NFS-e${numero ? ` nº <strong>${esc(numero)}</strong>` : ""} da <strong>${esc(EMP?.razao || "")}</strong>? O cancelamento vai para o governo e não tem volta.` }))) return;
  try {
    await api("POST", `/conta/empresas/${eid}/notas/${nid}/cancelar`, { motivo_codigo: codigo.trim(), motivo: motivo.trim() });
    alert("Nota cancelada no governo.");
  } catch (err) { alert(`Não cancelou: ${err.message}`); }
  notas(eid);
}

// ================================================================ aba Emitir: NFS-e

function limparEmissao() {
  const f = $("#f-emitir");
  f.reset();
  for (const el of $$('[aria-invalid="true"]', f)) erroCampo(el, "");
  esconder($("#erro-emitir"), $("#ok-emitir"), $("#erro-nfe"), $("#ok-nfe"));
  $("#dica-repetir").hidden = true; $("#r-emitir").textContent = ""; $("#r-cep").textContent = ""; $("#r-liquido").textContent = "";
  f.competencia.value = hoje();
  consultarRtc(); marcarAmbiente(); ambienteServidor();
}
const hoje = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);

// O tomador nunca é a própria empresa que emite (a contadora pôs o CNPJ do emissor no tomador, 30/11). O servidor já
// recusa (dps.py); aqui o aviso aparece enquanto ela digita, embaixo do campo.
function conferirTomador(final) {
  const f = $("#f-emitir"), d = dig(f.doc.value);
  if (EMP && d && d === EMP.cnpj) {
    erroCampo(f.doc, `Esse é o CNPJ da própria ${EMP.razao}, que está emitindo. Coloque o CPF ou CNPJ de quem contratou o serviço.`);
    return false;
  }
  if (final && d && d.length !== 11 && d.length !== 14) { erroCampo(f.doc, "CPF tem 11 dígitos e CNPJ tem 14."); return false; }
  erroCampo(f.doc, "");
  return true;
}
$("#f-emitir").doc.addEventListener("input", () => conferirTomador(false));
$("#f-emitir").doc.addEventListener("blur", () => conferirTomador(true));

// Contrato recorrente (licitação de prefeitura): mesma nota todo mês, muda só a competência. Preenche o formulário
// com a nota escolhida e deixa a competência para a pessoa conferir; nada é enviado sem clicar em Emitir.
function repetir(n) {
  irPara(`#empresa/${EMP.id}/emitir`); abrirTipo("servico");
  const f = $("#f-emitir"), s = n.servico || {}, t = s.tomador || {};
  f.codigo_servico.value = s.codigo_servico || ""; f.descricao.value = s.descricao || ""; f.nbs.value = s.nbs || "";
  f.valor.value = Number(n.valor).toFixed(2).replace(".", ",");
  if (s.aliquota_simples && !$("#l-simples").hidden) f.aliquota_simples.value = s.aliquota_simples.replace(".", ",");
  f.doc.value = t.documento || ""; f.nome.value = t.nome || ""; f.email.value = t.email || "";
  for (const k of CAMPOS_END) f[k].value = t[k] || "";
  f.cidade.value = t.municipio_ibge ? `IBGE ${t.municipio_ibge}` : "";
  $("#end-tomador").open = Boolean(t.cep);
  const ret = s.retencoes || {};
  for (const k of CAMPOS_RET) f[k].value = ret[k] ? (ret[k] / 100).toFixed(2).replace(".", ",") : "";
  f.aliquota_iss.value = ret.aliquota_iss || ""; f.iss_retido.checked = Boolean(ret.iss_retido);
  f.pis_cofins_retidos.checked = Boolean(ret.pis_cofins_retidos);
  $("#retencoes").open = Boolean(s.retencoes);
  f.sem_rtc.checked = Boolean(s.nbs) && !n.ibscbs;
  consultarRtc(); conferirTomador(true);
  f.ambiente.value = n.producao && EU.producao ? "producao" : "teste"; marcarAmbiente();
  const d = $("#dica-repetir"); d.hidden = false;
  d.textContent = `Copiado da nota de ${data(n.criada)}. Confira a competência antes de emitir.`;
  f.scrollIntoView({ behavior: "smooth", block: "start" }); f.competencia.focus();
}

// Endereço do tomador: vai inteiro ou não vai (o servidor recusa pela metade). O CEP preenche rua, bairro e o código IBGE.
const CAMPOS_END = ["cep", "logradouro", "numero", "complemento", "bairro", "municipio_ibge"];
function enderecoDoForm(f) {
  const end = Object.fromEntries(CAMPOS_END.map((k) => [k, f[k].value.trim()]).filter(([, v]) => v));
  if (end.cep) end.cep = end.cep.replace(/\D/g, "");
  return end;
}
async function buscarCep(f) {
  const cep = f.cep.value.replace(/\D/g, ""), saida = $("#r-cep");
  if (cep.length !== 8) return;
  saida.textContent = "Buscando o CEP…";
  try {
    const d = await (await fetch(`https://viacep.com.br/ws/${cep}/json/`)).json();
    if (d.erro) { saida.textContent = "CEP não encontrado: preencha à mão."; return; }
    f.logradouro.value ||= d.logradouro || ""; f.bairro.value ||= d.bairro || "";
    f.municipio_ibge.value = d.ibge || ""; f.cidade.value = d.localidade ? `${d.localidade}/${d.uf}` : "";
    saida.textContent = "Endereço preenchido pelo CEP. Confira e coloque o número.";
    f.numero.focus();
  } catch { saida.textContent = "Não consegui consultar o CEP agora."; }
}

// Retenções na fonte: em reais no formulário; o servidor confere e monta tribFed e o ISS retido.
const CAMPOS_RET = ["irrf", "csll", "inss", "pis", "cofins"];
// "1.500,00" e "1500,00" (brasileiro) e "1500.00" (ponto decimal) valem o mesmo.
const num = (v) => { const t = String(v || "").trim(); return Number(t.includes(",") ? t.replace(/\./g, "").replace(",", ".") : t) || 0; };
function retencoesDoForm(f) {
  const r = Object.fromEntries(CAMPOS_RET.map((k) => [k, num(f[k].value).toFixed(2)]));
  Object.assign(r, { iss_retido: f.iss_retido.checked, aliquota_iss: f.aliquota_iss.value.replace(",", ".").trim(),
    pis_cofins_retidos: f.pis_cofins_retidos.checked });
  return r.iss_retido || r.aliquota_iss || CAMPOS_RET.some((k) => Number(r[k]) > 0) ? r : undefined;
}
function totalRetido(f) {
  const federais = CAMPOS_RET.filter((k) => !["pis", "cofins"].includes(k) || f.pis_cofins_retidos.checked)
    .reduce((s, k) => s + num(f[k].value), 0);
  const iss = f.iss_retido.checked ? num(f.valor.value) * num(f.aliquota_iss.value) / 100 : 0;
  $("#r-liquido").textContent = federais + iss > 0 ? `Retido informado: ${brl(federais + iss)}. O valor oficial de cada retenção é o que sai na nota.` : "";
}

// IBS/CBS da Reforma: o motor oficial da Receita (o mesmo jar da calculadora) classifica o NBS; quem calcula o valor
// exato é a Sefin, dentro da nota. A prévia usa a base de cálculo e as alíquotas de referência do mesmo motor.
let RTC = null;
const pegar = (u) => fetch(u).then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))));
function dataRtc(f) { return f.competencia.value || new Date().toISOString().slice(0, 10); }
async function consultarRtc() {
  const f = $("#f-emitir"), nbs = f.nbs.value.replace(/\D/g, ""), classe = $("#rtc-classe"), escolha = $("#rtc-escolha");
  RTC = null; escolha.hidden = true; $("#rtc-previa").textContent = "";
  $("#rtc").hidden = nbs.length !== 9;
  if (nbs.length !== 9) return;
  classe.textContent = "Consultando o motor oficial…";
  const d = dataRtc(f);
  try {
    const [cls, ind] = await Promise.all([
      pegar(`/api/calculadora/nfse/situacoes-classificacoes-tributarias?nbs=${nbs}&data=${d}`),
      pegar(`/api/calculadora/nfse/indicador-operacao?dataOcorrenciaFatoGerador=${d}&nbs=${nbs}`)]);
    RTC = { cls, ind };
  } catch { classe.textContent = "O motor oficial não respondeu agora. Tente de novo ou marque “Emitir sem o grupo IBS/CBS”."; return; }
  if (!RTC.cls.length || !RTC.ind.length) {
    classe.textContent = "O motor oficial não tem classificação de IBS/CBS para este NBS nesta data. Confira o NBS."; RTC = null; return;
  }
  const opcoes = [];
  for (const c of RTC.cls) for (const i of RTC.ind) opcoes.push({ c, i });
  RTC.opcoes = opcoes;
  if (opcoes.length > 1) {
    escolha.hidden = false;
    f.classe_rtc.innerHTML = opcoes.map((o, k) => `<option value="${k}">CST ${esc(o.c.codigoSituacaoTributaria)} · ${esc(o.c.codigoClassificacaoTributaria)} ${esc(o.c.descricaoClassificacaoTributaria)} · operação ${esc(o.i.cIndOp)}</option>`).join("");
  }
  mostrarClasse(); previa();
}
function opcaoRtc() { return RTC && RTC.opcoes[RTC.opcoes.length > 1 ? Number($("#f-emitir").classe_rtc.value) : 0]; }
function mostrarClasse() {
  const o = opcaoRtc();
  if (!o) return;
  $("#rtc-classe").textContent = `CST ${o.c.codigoSituacaoTributaria} · cClassTrib ${o.c.codigoClassificacaoTributaria}: ${o.c.descricaoClassificacaoTributaria} ` +
    `Operação ${o.i.cIndOp} (${o.i.tipoOperacao}); incide em: ${o.i.localIncidencia}.`;
}
async function aliquotaRef(caminho) {
  try { return (await pegar(`/api/calculadora/dados-abertos/${caminho}`)).aliquotaReferencia; } catch { return null; }
}
async function previa() {
  const f = $("#f-emitir"), saida = $("#rtc-previa"), valor = num(f.valor.value);
  if (!RTC || !valor || f.sem_rtc.checked) { saida.textContent = ""; return; }
  const d = dataRtc(f);
  const mun = String(f.municipio_ibge.value || EMP?.municipio_ibge || "");
  const iss = f.aliquota_iss.value ? valor * num(f.aliquota_iss.value) / 100 : 0;
  try {
    const r = await fetch("/api/calculadora/nfse/base-calculo", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ anoFatoGerador: Number(d.slice(0, 4)), valorServico: valor, iss, pis: num(f.pis.value), cofins: num(f.cofins.value) }) });
    const { baseCalculo } = await r.json();
    const [cbs, uf, munic] = await Promise.all([aliquotaRef(`aliquota-uniao?data=${d}`),
      mun ? aliquotaRef(`aliquota-uf?codigoUf=${mun.slice(0, 2)}&data=${d}`) : null,
      mun ? aliquotaRef(`aliquota-municipio?codigoMunicipio=${mun}&data=${d}`) : null]);
    const ibs = (Number(uf) || 0) + (Number(munic) || 0);
    const detalhe = uf != null ? ` (estadual ${pct(Number(uf) || 0)} + municipal ${pct(Number(munic) || 0)})` : "";
    saida.textContent = `Prévia: base ${brl(baseCalculo)}` + (cbs != null ? ` · CBS ${pct(cbs)} ≈ ${brl(baseCalculo * cbs / 100)}` : "") +
      (uf != null ? ` · IBS ${pct(ibs)}${detalhe} ≈ ${brl(baseCalculo * ibs / 100)}` : "") + ". O valor oficial é o que a Sefin calcula na nota.";
  } catch { saida.textContent = ""; }
}

// Alíquota do Simples (pTotTribSN): só ME/EPP optante informa; MEI e regime normal o governo recusa (E0710 a E0713).
// A última usada fica lembrada neste navegador, por empresa, porque muda pouco de uma nota para outra.
const chaveSimples = (eid) => `na_simples_${eid}`;
function campoSimples() {
  const f = $("#f-emitir"), simples = EMP?.regime === "simples";
  // Simples híbrido: CBS e IBS por fora do Simples, então toda nota leva o grupo IBS/CBS (o servidor também recusa sem NBS).
  const hibrido = simples && Boolean(EMP?.ibscbs_regular);
  f.nbs.required = hibrido;
  $("#nbs-rotulo").textContent = hibrido ? "NBS (9 dígitos, obrigatório no Simples híbrido)" : "NBS (9 dígitos, liga o IBS/CBS)";
  $("#rtc-hibrido").hidden = !hibrido;
  f.sem_rtc.disabled = hibrido;
  if (hibrido) f.sem_rtc.checked = false;
  $("#l-simples").hidden = !simples;
  if (!simples) { f.aliquota_simples.value = ""; return; }
  try { f.aliquota_simples.value ||= localStorage.getItem(chaveSimples(EMP.id)) || ""; } catch { /* sem armazenamento */ }
}
function aliquotaSimplesDoForm(f) {
  if ($("#l-simples").hidden) return undefined;
  const v = f.aliquota_simples.value.trim();
  try { localStorage.setItem(chaveSimples(EMP.id), v); } catch { /* sem armazenamento */ }
  return v || undefined;
}
// Sem escolha explícita o servidor pergunta ao mesmo motor; a escolha só vai quando o NBS tem mais de uma opção.
function ibscbsDoForm(f) {
  if (f.sem_rtc.checked) return false;
  const o = RTC && RTC.opcoes.length > 1 ? opcaoRtc() : null;
  return o ? { cst: o.c.codigoSituacaoTributaria, cclass_trib: o.c.codigoClassificacaoTributaria, cind_op: o.i.cIndOp } : undefined;
}

// Resumo antes de emitir com valor fiscal: valor, de quem e para quem, com os nomes, para o erro de empresa aparecer.
function resumoNota(valor, tomadorNome, tomadorDoc) {
  const para = tomadorNome || tomadorDoc ? `<strong>${esc(tomadorNome || fmtDoc(tomadorDoc))}</strong>${tomadorNome && tomadorDoc ? ` (${esc(fmtDoc(tomadorDoc))})` : ""}`
    : "<strong>tomador não identificado</strong>";
  return `Emitir nota de <strong>${esc(brl(valor))}</strong> de <strong>${esc(EMP.razao)}</strong> (${esc(fmtDoc(EMP.cnpj))}) para ${para}?`;
}

$("#f-emitir").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target, erro = $("#erro-emitir"), ok = $("#ok-emitir"), saida = $("#r-emitir"), e = EMP;
  esconder(erro, ok); saida.textContent = "";
  const camposOk = obrigatoriosOk(f), tomadorOk = conferirTomador(true);
  if (!camposOk || !tomadorOk) {
    mostrarErro(erro, "Confira os campos marcados em vermelho antes de emitir.");
    (f.querySelector('[aria-invalid="true"]') || erro).focus();
    return;
  }
  const ambiente = f.ambiente.value;
  if (ambiente === "producao" && !(await confirmar({ titulo: "Emitir nota com valor fiscal?", botao: "Emitir com valor fiscal",
    html: resumoNota(num(f.valor.value), f.nome.value.trim(), dig(f.doc.value)),
    dica: "Ela vale para a Receita e para a prefeitura. Depois de emitida, só sai cancelando." }))) return;
  const tomador = f.doc.value.trim() ? { documento: f.doc.value, nome: f.nome.value, email: f.email.value, ...enderecoDoForm(f) } : undefined;
  const b = $("#b-emitir"); b.disabled = true; saida.textContent = "Enviando ao governo…";
  try {
    const n = await api("POST", `/conta/empresas/${e.id}/notas`, { codigo_servico: f.codigo_servico.value, descricao: f.descricao.value,
      valor: f.valor.value, tomador, ambiente, competencia: f.competencia.value, nbs: f.nbs.value.replace(/\D/g, ""),
      retencoes: retencoesDoForm(f), ibscbs: ibscbsDoForm(f), aliquota_simples: aliquotaSimplesDoForm(f), ref: `painel-${Date.now()}` });
    if (n.status === "emitida") mostrarOk(ok, `Nota emitida${n.numero_nfse ? ` nº ${esc(n.numero_nfse)}` : ""}. <a href="#empresa/${esc(e.id)}/notas">Ver em Notas emitidas</a>.`);
    else if (n.status === "desconhecida") mostrarOk(ok, `O governo não respondeu ainda. A nota aparece em <a href="#empresa/${esc(e.id)}/notas">Notas emitidas</a> assim que ele confirmar.`);
    else mostrarErro(erro, "O governo recusou a nota. Nada foi emitido.", n.erros);
    if (n.status !== "recusada") ok.scrollIntoView({ behavior: "smooth", block: "center" });
    await carregar();
  } catch (err) {
    if (err.codigo === "sem_certificado") mostrarErro(erro, "Falta o certificado A1 deste cliente.", [{ mensagem: err.message }]);
    else mostrarErro(erro, "A nota não foi enviada.", [{ mensagem: err.message }]);
  } finally { b.disabled = false; saida.textContent = ""; }
};

{
  const f = $("#f-emitir");
  f.nbs.addEventListener("change", consultarRtc);
  f.competencia.addEventListener("change", consultarRtc);
  f.classe_rtc.addEventListener("change", () => { mostrarClasse(); previa(); });
  f.sem_rtc.addEventListener("change", previa);
  for (const k of ["valor", "aliquota_iss", "pis", "cofins", "irrf", "csll", "inss"]) f[k].addEventListener("input", () => { previa(); totalRetido(f); });
  for (const k of ["iss_retido", "pis_cofins_retidos"]) f[k].addEventListener("change", () => totalRetido(f));
  f.cep.addEventListener("blur", () => buscarCep(f));
  f.competencia.value = hoje();
}

// O botão diz o que vai sair: "nota de teste" ou "nota com valor fiscal" (vermelho), para ninguém emitir fiscal sem ver.
function marcarAmbiente() {
  const fiscal = $("#f-emitir").ambiente.value === "producao", b = $("#b-emitir");
  b.textContent = fiscal ? "Emitir nota com valor fiscal" : "Emitir nota de teste";
  b.classList.toggle("botao-fiscal", fiscal);
}
$$('#f-emitir input[name="ambiente"]').forEach((r) => { r.onchange = marcarAmbiente; });
function ambienteServidor() {
  if (!EU) return;
  for (const f of [$("#f-emitir"), $("#f-nfe")]) {
    f.querySelector('input[value="producao"]').disabled = !EU.producao;
    if (!EU.producao) f.querySelector('input[value="teste"]').checked = true;
  }
  marcarAmbiente(); marcarAmbienteNfe();
}

// Serviço ou produto: um de cada vez, para quem presta serviço não ver NCM e CSOSN (Beto, 27/11). O último usado fica
// lembrado neste navegador.
function abrirTipo(tipo) {
  const servico = tipo !== "produto";
  $("#nfse").hidden = !servico; $("#nfe").hidden = servico;
  for (const b of $$(".segmento [data-tipo]")) b.setAttribute("aria-checked", String(b.dataset.tipo === (servico ? "servico" : "produto")));
  try { localStorage.setItem("na_aba", servico ? "servico" : "produto"); } catch { /* sem armazenamento */ }
}
for (const b of $$("[data-tipo]")) b.addEventListener("click", () => abrirTipo(b.dataset.tipo));
try { abrirTipo(localStorage.getItem("na_aba") || "servico"); } catch { abrirTipo("servico"); }

// ================================================================ aba Emitir: NF-e de produto (modelo 55)
// O servidor monta, assina e manda à SEFAZ da UF da empresa; aqui só se junta o pedido e se mostra o que voltou.
const ESTADOS_NFE = { ...ESTADOS, denegada: "Denegada" };
const fNfe = $("#f-nfe"), fCad = $("#f-nfe-cadastro");

async function carregarNfe(eid) {
  const cad = await api("GET", `/conta/empresas/${eid}/nfe/cadastro`);
  if (!EMP || EMP.id !== eid) return;
  for (const k of ["ie", "fantasia", "telefone", "cep", "logradouro", "numero", "complemento", "bairro", "municipio", "serie_teste", "serie_producao"]) fCad[k].value = cad[k] || "";
  fCad.proximo_producao.value = ""; fCad.proximo_producao.placeholder = String(cad.proximo_producao);
  const regimeOk = ["simples", "mei"].includes(cad.regime);
  $("#nfe-cadastro-resumo").textContent = !regimeOk ? "Esta empresa é do regime normal: a NF-e por aqui ainda é só para Simples Nacional e MEI."
    : cad.pronto ? `Cadastro da NF-e: pronto (${cad.uf}, série de teste ${cad.serie_teste || 1}, próxima com valor fiscal nº ${cad.proximo_producao})`
    : "Cadastro da NF-e: falta preencher (inscrição estadual e endereço)";
  $("#nfe-cadastro-caixa").open = regimeOk && !cad.pronto;
  $("#b-nfe").disabled = !(regimeOk && cad.pronto);
}

async function notasNfe(eid) {
  const { notas: lista } = await api("GET", `/conta/empresas/${eid}/nfe`);
  if (!EMP || EMP.id !== eid) return;
  const base = `/conta/empresas/${esc(eid)}/nfe`;
  $("#nfe-notas").innerHTML = lista.length ? `<table class="notas"><thead><tr><th>Quando</th><th>Destinatário</th><th class="num">Valor</th><th>Situação</th></tr></thead><tbody>
    ${lista.map((n) => `<tr><td data-rotulo="Quando">${esc(n.criada.slice(0, 16).replace("T", " "))}</td><td data-rotulo="Destinatário">${esc(n.destinatario)}</td><td class="num" data-rotulo="Valor">${brl(n.valor)}</td>
      <td>${n.producao ? "" : '<span class="etiqueta">teste</span> '}${esc(ESTADOS_NFE[n.status] || n.status)} · série ${esc(n.serie)} nº ${esc(n.numero)}${n.status === "emitida" ? ` · <a href="${base}/${esc(n.id)}/pdf" target="_blank" rel="noopener">DANFE</a> · <a href="${base}/${esc(n.id)}/xml">XML</a> · <button type="button" class="secundario mini cancelar-nfe" data-n="${esc(n.id)}" data-num="${esc(n.numero)}">Cancelar</button>` : ""}${n.status === "cancelada" ? ` · <a href="${base}/${esc(n.id)}/evento">XML do cancelamento</a>` : ""}${errosHtml(n)}</td></tr>`).join("")}
    </tbody></table>` : '<p class="dica">Nenhuma NF-e ainda.</p>';
  $$("#nfe-notas .cancelar-nfe").forEach((b) => { b.onclick = () => cancelarNfe(eid, b.dataset.n, b.dataset.num); });
}

// Cancelamento da NF-e (evento 110111) vai à SEFAZ e não tem volta: só até 24 h da autorização, justificativa de 15+.
async function cancelarNfe(eid, nid, numero) {
  const just = prompt("Justificativa do cancelamento (15 caracteres ou mais, vai à SEFAZ):", "");
  if (just === null) return;
  if (just.trim().length < 15) { alert("A justificativa precisa ter 15 caracteres ou mais."); return; }
  if (!(await confirmar({ titulo: "Cancelar a NF-e?", botao: "Cancelar na SEFAZ",
    html: `Cancelar a NF-e nº <strong>${esc(numero)}</strong>? O cancelamento vai para a SEFAZ e não tem volta.` }))) return;
  try {
    await api("POST", `/conta/empresas/${eid}/nfe/${nid}/cancelar`, { justificativa: just.trim(), confirmar: true });
    alert("NF-e cancelada na SEFAZ.");
  } catch (err) { alert(`Não cancelou: ${err.message}`); }
  notasNfe(eid);
}

function linhaItem(item = {}) {
  const tr = document.createElement("tr");
  tr.innerHTML = `<td><input name="i_codigo" maxlength="60" required placeholder="Código" aria-label="Código" value="${esc(item.codigo || "")}"></td>
    <td><input name="i_descricao" maxlength="120" required placeholder="Descrição" aria-label="Descrição" value="${esc(item.descricao || "")}"></td>
    <td><input name="i_ncm" inputmode="numeric" required placeholder="NCM (8 dígitos)" aria-label="NCM" value="${esc(item.ncm || "")}"></td>
    <td><input name="i_quantidade" inputmode="decimal" required placeholder="Qtd." aria-label="Quantidade" value="${esc(item.quantidade || "1")}"></td>
    <td><input name="i_valor" inputmode="decimal" required placeholder="Valor un. (R$)" aria-label="Valor unitário" value="${esc(item.valor_unitario || "")}"></td>
    <td><select name="i_csosn" aria-label="CSOSN"><option>102</option><option>103</option><option>300</option><option>400</option><option>500</option></select></td>
    <td><button type="button" class="secundario mini" aria-label="Tirar item">×</button></td>`;
  tr.querySelector("button").onclick = () => { if ($("#nfe-itens").children.length > 1) { tr.remove(); totalNfe(); } };
  tr.querySelectorAll("input").forEach((i) => i.addEventListener("input", totalNfe));
  $("#nfe-itens").appendChild(tr);
}

function itensDoForm() {
  return [...$("#nfe-itens").children].map((tr) => ({ codigo: tr.querySelector('[name="i_codigo"]').value.trim(),
    descricao: tr.querySelector('[name="i_descricao"]').value.trim(), ncm: tr.querySelector('[name="i_ncm"]').value.replace(/\D/g, ""),
    quantidade: tr.querySelector('[name="i_quantidade"]').value.trim(), valor_unitario: tr.querySelector('[name="i_valor"]').value.trim(),
    csosn: tr.querySelector('[name="i_csosn"]').value }));
}

function totalNfe() {
  const soma = itensDoForm().reduce((s, i) => s + num(i.quantidade) * num(i.valor_unitario), 0) + num(fNfe.frete.value);
  $("#nfe-total").textContent = soma > 0 ? `Total da nota: ${brl(soma)}` : "";
  return soma;
}

async function cepPara(f, saida) {
  const cep = f.cep.value.replace(/\D/g, "");
  if (cep.length !== 8) return;
  saida.textContent = "Buscando o CEP…";
  try {
    const d = await (await fetch(`https://viacep.com.br/ws/${cep}/json/`)).json();
    if (d.erro) { saida.textContent = "CEP não encontrado: preencha à mão."; return; }
    f.logradouro.value ||= d.logradouro || ""; f.bairro.value ||= d.bairro || "";
    f.municipio.value = d.localidade || f.municipio.value;
    if (f.municipio_ibge) { f.municipio_ibge.value = d.ibge || ""; f.uf.value = d.uf || ""; f.municipio.value = d.localidade ? `${d.localidade}` : ""; }
    saida.textContent = `Endereço preenchido pelo CEP (${d.localidade}/${d.uf}). Confira e coloque o número.`;
    f.numero.focus();
  } catch { saida.textContent = "Não consegui consultar o CEP agora."; }
}

function marcarAmbienteNfe() {
  const fiscal = fNfe.ambiente.value === "producao", b = $("#b-nfe");
  b.textContent = fiscal ? "Emitir NF-e com valor fiscal" : "Emitir NF-e de teste";
  b.classList.toggle("botao-fiscal", fiscal);
}

$("#nfe-mais-item").onclick = () => linhaItem();
fNfe.frete.addEventListener("input", totalNfe);
fNfe.cep.addEventListener("blur", () => cepPara(fNfe, $("#r-nfe-cep")));
fCad.cep.addEventListener("blur", () => cepPara(fCad, $("#r-nfe-cadastro")));
fNfe.querySelectorAll('input[name="ambiente"]').forEach((r) => { r.onchange = marcarAmbienteNfe; });

fCad.onsubmit = async (ev) => {
  ev.preventDefault();
  const d = Object.fromEntries(["ie", "fantasia", "telefone", "cep", "logradouro", "numero", "complemento", "bairro", "municipio", "serie_teste", "serie_producao", "proximo_producao"].map((k) => [k, fCad[k].value.trim()]));
  try { await api("PUT", `/conta/empresas/${EMP.id}/nfe/cadastro`, d); $("#r-nfe-cadastro").textContent = "Cadastro salvo."; carregarNfe(EMP.id); }
  catch (err) { $("#r-nfe-cadastro").textContent = err.message; }
};

fNfe.onsubmit = async (ev) => {
  ev.preventDefault();
  const f = fNfe, erro = $("#erro-nfe"), ok = $("#ok-nfe"), ambiente = f.ambiente.value, e = EMP;
  esconder(erro, ok);
  if (!obrigatoriosOk(f)) { mostrarErro(erro, "Confira os campos marcados em vermelho antes de emitir."); return; }
  if (!f.municipio_ibge.value) { erroCampo(f.cep, "Preencha o CEP do destinatário: ele traz o município."); mostrarErro(erro, "Falta o CEP do destinatário."); return; }
  if (ambiente === "producao" && !(await confirmar({ titulo: "Emitir NF-e com valor fiscal?", botao: "Emitir com valor fiscal",
    html: resumoNota(totalNfe(), f.nome.value.trim(), dig(f.documento.value)), dica: "Ela vale para a SEFAZ. Depois de autorizada, só sai cancelando." }))) return;
  const destinatario = Object.fromEntries(["documento", "nome", "ie", "email", "cep", "logradouro", "numero", "complemento", "bairro", "municipio_ibge", "municipio", "uf"].map((k) => [k, f[k].value.trim()]));
  $("#r-nfe").textContent = "Enviando à SEFAZ…";
  try {
    const n = await api("POST", `/conta/empresas/${e.id}/nfe`, { destinatario, itens: itensDoForm(), frete: f.frete.value,
      forma_pagamento: f.forma_pagamento.value, presencial: f.presencial.checked, informacoes: f.informacoes.value, ambiente, ref: `painel-${Date.now()}` });
    if (n.status === "emitida") mostrarOk(ok, `NF-e autorizada: série ${esc(n.serie)} nº ${esc(n.numero)}. <a href="#empresa/${esc(e.id)}/notas">Ver em Notas emitidas</a>.`);
    else if (n.status === "desconhecida") mostrarOk(ok, "A SEFAZ não respondeu ainda. A NF-e aparece em Notas emitidas assim que ela confirmar.");
    else mostrarErro(erro, `${ESTADOS_NFE[n.status] || n.status}: a SEFAZ não autorizou a nota.`, n.erros);
    notasNfe(e.id);
  } catch (err) { mostrarErro(erro, "A NF-e não foi enviada.", [{ mensagem: err.message }]); }
  $("#r-nfe").textContent = "";
};

// ================================================================ conta: plano, chaves, conector, webhook, James Contador

function plano(eu, planos) {
  const p = eu.plano;
  const usadas = eu.empresas.reduce((s, e) => s + e.notas_no_mes, 0);
  const outros = planos.filter((x) => x.checkout && x.preco_mes > p.preco_mes);  // sobe de plano por empresas, não por notas
  const reais = (v) => Number(v).toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  $("#plano").innerHTML = `<h2>Plano ${esc(p.nome)}</h2>
    <p>${usadas} nota(s) neste mês${p.notas_mes == null ? " · notas ilimitadas" : ` de ${p.notas_mes}`} · ${p.empresas == null ? "clientes ilimitados" : `até ${p.empresas} cliente(s)`}</p>
    <div class="acoes">${outros.map((o) => `<a class="botao secundario" href="${esc(o.checkout)}">${esc(o.nome)}: R$ ${reais(o.preco_mes)}/mês${o.teste_dias ? `, ${o.teste_dias} dias grátis` : ""}</a>`).join("")}
    ${outros.length ? '<button type="button" class="secundario" id="ja-assinei">Já assinei: atualizar</button>' : ""}</div>
    ${p.whatsapp ? `<p><a class="botao secundario" href="https://wa.me/${encodeURIComponent(p.whatsapp)}?text=${encodeURIComponent("Sou assinante do Suporte da Nota Aberta")}" rel="noopener">Falar com o suporte no WhatsApp</a></p>` : ""}
    <p class="dica">${outros.length ? "Assine com o mesmo e-mail do login: o plano muda sozinho." : "Planos pagos aparecem aqui quando a cobrança estiver ligada."}</p>`;
  const b = $("#ja-assinei");
  if (b) b.onclick = async () => { await api("POST", "/conta/plano/atualizar"); carregar(); };
}

function chaves(eu) {
  const nomeEmp = (id) => (eu.empresas.find((e) => e.id === id) || {}).razao || id;
  $("#chaves").innerHTML = eu.chaves.length ? `<ul class="lista">${eu.chaves.map((c) => `<li><code>${esc(c.prefixo)}…</code> ${esc(c.nome)}${c.empresa_id ? ` <span class="etiqueta">só ${esc(nomeEmp(c.empresa_id))}</span>` : ""} <button type="button" class="secundario mini" data-p="${esc(c.prefixo)}">Revogar</button></li>`).join("")}</ul>` : "";
  const opcoes = '<option value="">Todas as empresas da conta</option>' + eu.empresas.map((e) => `<option value="${esc(e.id)}">Só ${esc(e.razao)}</option>`).join("");
  $("#f-chave").empresa_id.innerHTML = opcoes;
  $("#f-conector").empresa_id.innerHTML = opcoes;
  $$("#chaves [data-p]").forEach((b) => { b.onclick = async () => { await api("DELETE", `/conta/chaves/${b.dataset.p}`); carregar(); }; });
}

// Conector do Claude/ChatGPT: a chave vai no endereço (/mcp/<chave>), porque os dois só aceitam conector por URL com
// OAuth ou sem autenticação. É uma chave de API comum, chamada "Claude/ChatGPT": revogar a chave desliga o conector.
$("#f-conector").onsubmit = async (ev) => {
  ev.preventDefault();
  const r = await api("POST", "/conta/chaves", { nome: "Claude/ChatGPT", empresa_id: ev.target.empresa_id.value });
  $("#conector-url").textContent = `${location.origin}/mcp/${r.chave}`;
  $("#conector-novo").hidden = false;
  carregar();
};
$("#conector-copiar").onclick = async () => {
  try { await navigator.clipboard.writeText($("#conector-url").textContent); $("#conector-copiar").textContent = "Copiado"; } catch { /* sem área de transferência: a pessoa copia à mão */ }
};

$("#f-chave").onsubmit = async (ev) => {
  ev.preventDefault();
  const r = await api("POST", "/conta/chaves", { nome: ev.target.nome.value, empresa_id: ev.target.empresa_id.value });
  const p = $("#chave-nova"); p.hidden = false; p.textContent = `Sua chave: ${r.chave} (${r.aviso})`;
  ev.target.reset(); carregar();
};

// Webhook: um endereço por conta; o segredo aparece uma vez (igual à chave). As últimas entregas ficam visíveis
// para a pessoa saber se o sistema dela recebeu, sem precisar perguntar ao suporte.
async function webhookCarregar() {
  const w = await api("GET", "/conta/webhook");
  const ST = (x) => x.status_http >= 200 && x.status_http < 300 ? "entregue" : (x.erro || `HTTP ${x.status_http}`);
  $("#webhook").innerHTML = w.webhook ? `<p>Enviando para <code>${esc(w.webhook.url)}</code>
    <button type="button" class="secundario mini" id="wh-teste">Enviar teste</button>
    <button type="button" class="secundario mini" id="wh-apagar">Apagar</button></p>
    ${w.entregas.length ? `<ul class="lista">${w.entregas.map((x) => `<li><code>${esc(x.evento)}</code> · tentativa ${x.tentativa} · ${esc(ST(x))} · ${esc(x.criada.slice(0, 16).replace("T", " "))}</li>`).join("")}</ul>` : '<p class="dica">Nenhum envio ainda.</p>'}` : "";
  if (!w.webhook) return;
  $("#wh-teste").onclick = async () => {
    const r = await api("POST", "/conta/webhook/teste");
    const p = $("#webhook-resultado"); p.hidden = false;
    p.textContent = r.ok ? `Teste entregue (HTTP ${r.status_http}).` : `O seu sistema não confirmou o teste: ${r.motivo || `HTTP ${r.status_http}`}.`;
    webhookCarregar();
  };
  $("#wh-apagar").onclick = async () => { await api("DELETE", "/conta/webhook"); $("#webhook-resultado").hidden = true; webhookCarregar(); };
}
$("#f-webhook").onsubmit = async (ev) => {
  ev.preventDefault();
  const p = $("#webhook-resultado"); p.hidden = false;
  try {
    const r = await api("PUT", "/conta/webhook", { url: ev.target.url.value });
    p.textContent = `Salvo. Segredo para conferir a assinatura: ${r.segredo} (${r.aviso})`;
    ev.target.reset(); webhookCarregar();
  } catch (e) { p.textContent = e.message; }
};

// James Contador (contador.py): a conversa fica só neste navegador (sessionStorage); o servidor não guarda o texto.
// Emitir, cancelar e editar voltam como "pendentes" e só rodam quando a pessoa toca em Confirmar.
const CONV = "na_contador";
let conversa = [];
try { conversa = JSON.parse(sessionStorage.getItem(CONV) || "[]"); } catch { conversa = []; }
function guardarConversa() { try { sessionStorage.setItem(CONV, JSON.stringify(conversa.slice(-20))); } catch { /* sem armazenamento */ } }
function desenharConversa(pendentes = []) {
  const caixa = $("#contador-conversa");
  caixa.innerHTML = conversa.map((m) => `<div class="msg ${m.papel === "pessoa" ? "pessoa" : "james"}">${esc(m.texto)}</div>`).join("")
    + pendentes.map((p, k) => `<div class="acao"><span>${esc(p.resumo)}</span><button type="button" data-k="${k}">Confirmar</button></div>`).join("");
  caixa.querySelectorAll(".acao button").forEach((b) => {
    b.onclick = async () => {
      const p = pendentes[Number(b.dataset.k)];
      if (p.args.ambiente === "producao" && !(await confirmar({ titulo: "Emitir nota com valor fiscal?", botao: "Emitir com valor fiscal",
        html: esc(p.resumo), dica: "Ela vale para a Receita e para a prefeitura." }))) return;
      b.disabled = true; b.textContent = "Enviando…";
      try {
        const r = await api("POST", "/conta/contador/confirmar", { nome: p.nome, args: p.args });
        const n = r.resultado || {};
        conversa.push({ papel: "james", texto: `Feito: ${p.resumo}.` + (n.status ? ` Situação: ${ESTADOS[n.status] || n.status}${n.numero_nfse ? `, nº ${n.numero_nfse}` : ""}.` : "") });
      } catch (err) { conversa.push({ papel: "james", texto: `Não deu: ${err.message}` }); }
      guardarConversa(); desenharConversa(); carregar();
    };
  });
  caixa.scrollTop = caixa.scrollHeight;
}
async function contadorEstado() {
  try {
    const e = await api("GET", "/conta/contador");
    $("#contador").hidden = !e.ligado;
    $("#contador-estado").textContent = e.parado_pelo_teto ? "O James Contador bateu o teto de hoje; volta amanhã."
      : `${e.mensagens_restantes} mensagem(ns) hoje.`;
  } catch { $("#contador").hidden = true; }
  desenharConversa();
}
$("#f-contador").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target, texto = f.texto.value.trim();
  if (!texto) return;
  conversa.push({ papel: "pessoa", texto }); f.texto.value = ""; desenharConversa();
  const botao = f.querySelector("button[type=submit]"); botao.disabled = true; botao.textContent = "Pensando…";
  try {
    const r = await api("POST", "/conta/contador", { mensagens: conversa });
    conversa.push({ papel: "james", texto: r.texto || "…" });
    guardarConversa(); desenharConversa(r.pendentes || []);
    $("#contador-estado").textContent = `${r.mensagens_restantes} mensagem(ns) hoje.`;
  } catch (err) { conversa.push({ papel: "james", texto: err.message }); guardarConversa(); desenharConversa(); }
  botao.disabled = false; botao.textContent = "Enviar";
};
$("#contador-limpar").onclick = () => { conversa = []; guardarConversa(); desenharConversa(); };

// ================================================================ cliente sem certificado: cadastro pelo CNPJ

// UF e município vêm das tabelas da própria calculadora (motor da Receita).
let UFS = null;
async function carregarUfs(selUf, selMun) {
  try {
    UFS ||= (await (await fetch("/api/calculadora/dados-abertos/ufs")).json()).sort((a, b) => a.sigla.localeCompare(b.sigla));
  } catch { selUf.innerHTML = '<option value="">Não consegui carregar</option>'; return; }
  selUf.innerHTML = '<option value="">Escolha</option>' + UFS.map((u) => `<option>${esc(u.sigla)}</option>`).join("");
  selUf.onchange = async () => {
    selMun.disabled = true;
    const lista = await (await fetch(`/api/calculadora/dados-abertos/ufs/municipios?siglaUf=${encodeURIComponent(selUf.value)}`)).json();
    selMun.innerHTML = '<option value="">Escolha</option>' + lista.map((x) => `<option value="${x.codigo}">${esc(x.nome)}</option>`).join(""); selMun.disabled = false;
  };
}
carregarUfs($("#f-empresa").uf, $("#f-empresa").municipio);

// A mesma empresa pode estar em várias contas: quem cadastra um CNPJ que já existe prova com o certificado A1 dele.
function entrarComCertificado(r) {
  const caixa = $("#r-empresa");
  caixa.innerHTML = `<span>${esc(r.mensagem)}</span>
    <span class="f-entrar"><input type="file" name="pfx" accept=".pfx,.p12" aria-label="Certificado A1 (.pfx)">
    <input type="password" name="senha" placeholder="Senha do certificado" aria-label="Senha do certificado">
    <button type="button" class="secundario">Enviar certificado</button></span>`;
  // Um span, não um <form>: a caixa já fica dentro do formulário da empresa, e form dentro de form o navegador descarta.
  const f = { pfx: $('[name="pfx"]', caixa), senha: $('[name="senha"]', caixa) };
  $(".f-entrar button", caixa).onclick = async () => {
    const arquivo = f.pfx.files[0];
    if (!arquivo || arquivo.size > 64 * 1024) { erroCampo(f.pfx, "Escolha o arquivo .pfx (até 64 KB)."); return; }
    try {
      const x = await api("POST", `/conta/empresas/${encodeURIComponent(r.empresa_id)}/certificado`, { pfx_base64: await base64Arquivo(arquivo), senha: f.senha.value });
      $("#f-empresa").reset(); abrirNovo(false);
      AVISO = x.mensagem || "Pronto: a empresa entrou na sua conta.";
      await carregar(false); irPara(`#empresa/${x.empresa_id || r.empresa_id}`);
    } catch (err) { erroCampo(f.pfx, err.message); }
  };
}

$("#f-empresa").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  if (!obrigatoriosOk(f)) return;
  try {
    const r = await api("POST", "/conta/empresas", { cnpj: f.cnpj.value, razao: f.razao.value, municipio_ibge: Number(f.municipio.value), regime: f.regime.value });
    if (r.pendente) { entrarComCertificado(r); return; }  // CNPJ já em outra conta: entra subindo o A1 dela
    f.reset(); abrirNovo(false);
    AVISO = "Cliente cadastrado. Agora envie o certificado A1 dele para emitir.";
    await carregar(false); irPara(`#empresa/${r.id}`);
  } catch (err) {
    const alvo = /cnpj/i.test(err.codigo || "") ? f.cnpj : /municipio/.test(err.codigo || "") ? f.municipio : /razao/.test(err.codigo || "") ? f.razao : null;
    if (alvo) erroCampo(alvo, err.message); else $("#r-empresa").textContent = err.message;
  }
};

// ================================================================ carga

// `rotear=false` quando quem chama vai mudar de página logo depois: senão a página atual consumiria o AVISO.
async function carregar(rotear = true) {
  try { EU = await api("GET", "/conta/eu"); } catch (e) {
    $("#fora").hidden = false; $("#dentro").hidden = true;
    if (e.status !== 401) $("#fora").querySelector("p:not(.rotulo)").textContent = e.message;
    return;
  }
  const { planos } = await api("GET", "/conta/planos");
  $("#fora").hidden = true; $("#dentro").hidden = false;
  $("#quem").textContent = EU.usuario.email;
  const amb = $("#ambiente");
  amb.hidden = false;
  amb.textContent = EU.producao ? "Escolha em cada nota: Teste (sem valor fiscal) ou Valor fiscal (nota de verdade)."
    : "Este servidor só emite nota de teste (ambiente de teste do governo): as notas NÃO têm valor fiscal.";
  amb.classList.toggle("faixa-teste", !EU.producao);
  if (EMP) EMP = EU.empresas.find((e) => e.id === EMP.id) ? EMP : null;
  if (EMP) Object.assign(EMP, EU.empresas.find((e) => e.id === EMP.id));
  ambienteServidor();
  plano(EU, planos); chaves(EU); webhookCarregar().catch(() => {}); contadorEstado();
  if (rotear) rota();
}

enfeitar();
carregar();
