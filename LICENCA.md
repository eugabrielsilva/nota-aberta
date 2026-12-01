# Licença da Nota Aberta

**Desde 27/11/2026 o código da Nota Aberta é AGPL-3.0-only** (texto em [`LICENSE`](LICENSE)), com uma
**licença comercial** à parte para quem não quer ou não pode cumprir a AGPL. Decisão do Thiago, 27/11/2026: *"mudar a
licença dele pra AGPL as próximas versões ou mediante valor comercial"*.

## O que vale para cada versão

| versão | licença |
|---|---|
| até o commit `fb10452b` do monorepo (27/11/2026), e tudo o que o espelho público `thiagopatzdorf/nota-aberta` publicou até essa data | **MIT**, para sempre: quem já tem uma cópia continua com os direitos da MIT ([`LICENSE-MIT-ATE-2026-11-27`](LICENSE-MIT-ATE-2026-11-27)) |
| daqui em diante | **AGPL-3.0-only** ou **licença comercial**, à escolha de quem usa |

Uma licença não volta atrás sobre o que já foi entregue: a troca vale para as versões novas.

## Em uma linha

- **AGPL-3.0**: grátis. Pode usar, mudar e vender, mas quem oferece a Nota Aberta (ou um derivado) como serviço pela
  rede tem de entregar o código-fonte completo, com as mudanças, a quem usa o serviço, sob a mesma AGPL.
- **Comercial**: para embutir num produto fechado, oferecer como SaaS sem abrir o código ou revender com outra marca.
  Valor por contrato com a Genesis Innovation: [genesisinnovation.io](https://genesisinnovation.io).

## Preços de referência (proposta de 01/12/2026)

Valores de referência, ancorados nos preços da casa, com deflator de 50% (o custo de software cai a zero); o contrato fecha o valor. Usar o serviço hospedado em
`reforma.genesisinnovation.io` é grátis e não exige licença.

| o que | valor |
|---|---|
| AGPL-3.0 (uso próprio, ou serviço com o código aberto) | grátis |
| Licença comercial (embutir, SaaS fechado, revenda) | R$ 150/mês por produto, ou R$ 750 uma vez |
| Licença comercial com a marca do cliente (white-label) | R$ 290/mês |
| Suporte no WhatsApp (já existe) | R$ 100/mês, [link](https://pagar.genesisinnovation.io/p/9vsw2gjw) |
| Suporte com SLA | R$ 150/mês |
| Implantação (integração com o ERP, volume de órgão público) | R$ 1.000 a R$ 5.000 conforme o escopo |

Todo pagamento tem 7 dias de garantia. Licença comercial e sob medida: comercial@genesisinnovation.io.

## Componentes de terceiros

Continuam com as próprias licenças ([`NOTICE.md`](NOTICE.md)): o motor da Receita Federal (MIT, compilado sem
alteração), o porte do emissor-nfse-nacional em `dps.py` (MIT, aviso preservado) e as bibliotecas do `requirements.txt`.
A MIT permite redistribuir esses trechos dentro de uma obra AGPL, desde que o aviso deles fique.

## Contribuições

Contribuição de fora só entra com a concordância expressa, no PR, de que a Genesis Innovation pode distribuí-la sob a
AGPL-3.0 **e** sob a licença comercial. Sem isso, a Genesis não pode oferecer a licença comercial sobre aquele trecho.
