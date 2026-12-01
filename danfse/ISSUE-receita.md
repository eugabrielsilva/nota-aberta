# DANFSe: "Ambiente Gerador" sai "Homologação" em nota de produção e a linha da Lei 12.741 ignora o pTotTribSN do Simples

Versão: commit `8d79e6b` (release 1.0.0, o registrado na Portaria Cotec 342/2026).

Encontramos os dois defeitos abaixo no PDF de uma NFS-e real de produção (`tpAmb=1`, `ambGer=2`, ME/EPP do Simples
Nacional com `pTotTribSN=6.00`, `vServ=450.00`). Propomos a correção de cada um e deixamos o patch completo, com testes,
no fim. `go test ./...` passa inteiro com ele.

## 1. `ambGer` traduzido como produção/homologação

`internal/domain/presentation/danfse_format.go`, linhas 109-112:

```go
mapaAmbienteGerador = map[string]string{
    "1": "Ambiente de Produção",
    "2": "Ambiente de Homologação",
}
```

`ambGer` é o ambiente que **gerou** a NFS-e, não o ambiente de produção ou de homologação (esse é o `tpAmb`, que já sai
certo em "Tipo de Ambiente"). Pelo leiaute (`tiposSimples_v1.01.xsd`, `TSAmbGeradorNFSe`): "1 - Prefeitura; 2 - Sistema
Nacional da NFS-e". Hoje toda nota emitida pelo Emissor Nacional sai com "Ambiente Gerador: Ambiente de Homologação",
inclusive as de produção, e quem a recebe acha que a nota não tem valor fiscal.

Correção proposta:

```go
mapaAmbienteGerador = map[string]string{
    "1": "Prefeitura",
    "2": "Sistema Nacional da NFS-e",
}
```

## 2. Lei 12.741 com R$ 0,00 para o Simples Nacional

`internal/service/danfse_tax_totals.go` (`montarLinhaTotaisTributos`) só olha `vTotTrib` e `pTotTrib`. O grupo `totTrib`
é uma escolha (`vTotTrib | pTotTrib | indTotTrib | pTotTribSN`), e a ME/EPP do Simples informa `pTotTribSN`. O modelo
(`models.TotTrib`) nem lê esse campo, então a linha sai "Federais: R$ 0,00; Estaduais: R$ 0,00; Municipais: R$ 0,00;"
para quem informou o percentual.

Correção proposta: ler `pTotTribSN` em `models.TotTrib` e, quando os outros totais estão zerados e `pTotTribSN > 0`,
mostrar o total aproximado `vServ × pTotTribSN / 100` com o percentual:

```
Totais aproximados dos Tributos cfe. Lei nº 12.741/2012: R$ 27,00 (6,00%, Simples Nacional)
```

## 3. (menor) Teste instável em `internal/controller/logging_test.go`

`TestLogRequests_RedacaoNuncaLogaBodyOuQuery` procura o texto `"557"` no log, e ele aparece por acaso nos nanossegundos
do `timestamp` ou no `request_id`: medimos 2 falhas em 200 execuções (`go test -count=200 -run
TestLogRequests_RedacaoNuncaLogaBodyOuQuery ./internal/controller/`). Trocar o número da nota do teste por um valor com
letras (`NUM557SENSIVEL`) resolve: 1.000 de 1.000 passaram.

## Patch

Arquivo `0001-ambiente-gerador-e-lei-12741-simples.patch` (aplica com `git apply` sobre `8d79e6b`). Testes novos:
`TestApresentadorDanfse_NotaDeProducaoDoSistemaNacionalNaoDizHomologacao`,
`TestMontarLinhaTotaisTributos_SimplesNacionalNaoSaiZerado`, `TestMontarLinhaTotaisTributos_SimplesNacionalArredondaCentavo`
e `TestMontarLinhaTotaisTributos_SimplesNacionalLidoDoXML`. Conferimos também gerando o PDF da mesma nota com os dois
binários: antes "Ambiente de Homologação" e "R$ 0,00", depois "Sistema Nacional da NFS-e" e "R$ 27,00 (6,00%, Simples
Nacional)".

Enquanto a correção não entra no repositório, aplicamos este patch na nossa compilação e voltamos ao commit oficial puro
assim que ele trouxer a correção.
