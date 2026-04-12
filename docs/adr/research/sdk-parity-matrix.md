# Matriz de paridade de SDKs — Java vs .NET para pdf-health-data-extractor

Contexto: subsídio técnico para [ADR-001](../ADR-001-stack-migration-feasibility.md).

Todas as integrações do stack atual são listadas, com o pacote equivalente em
Java e .NET, versão atual, maturidade (GA/Preview) e nota subjetiva.

**Legenda de maturidade:**
`GA` — generally available, mantido pela Microsoft
`BETA` — em preview
`3P` — biblioteca de terceiros (sem suporte Microsoft oficial)

## Integrações Azure AI

| Serviço atual (Python)                | Java                                                 | .NET                                                       | Vencedor     |
| ------------------------------------- | ---------------------------------------------------- | ---------------------------------------------------------- | ------------ |
| `azure-ai-documentintelligence`       | `azure-ai-documentintelligence` (GA, mantida por MS) | `Azure.AI.DocumentIntelligence` (GA, mantida por MS)       | **empate**   |
| `azure-ai-vision-imageanalysis`       | `azure-ai-vision-imageanalysis` (GA)                 | `Azure.AI.Vision.ImageAnalysis` (GA)                       | **empate**   |
| `azure-ai-textanalytics` (TA4H)       | `azure-ai-textanalytics` (GA, TA4H suportado)        | `Azure.AI.TextAnalytics` (GA, TA4H suportado)              | **empate**   |
| `openai` (para Azure OpenAI/Foundry)  | `azure-ai-openai` (GA) + `azure-ai-inference` (BETA) | `Azure.AI.OpenAI` (GA 2.0) + `Azure.AI.Inference` (BETA)   | **Python >> ambos** |
| `azure-identity` (Managed Identity)   | `azure-identity` (GA)                                | `Azure.Identity` (GA)                                      | **empate**   |
| `azure-monitor-opentelemetry`         | `applicationinsights-java` agent (GA)                | `Azure.Monitor.OpenTelemetry.AspNetCore` (GA)              | **empate**   |

**Observação sobre Foundry/Mistral e Azure AI SDKs em geral**: o modelo
`mistral-large-3` da cascata roda no Azure AI Foundry. Todos os SDKs
(Python, Java, .NET) acessam via endpoint OpenAI-compatible ou via
`azure-ai-inference`.

Contrariamente à intuição comum, **Python é historicamente a linguagem
de referência para Azure AI / Cognitive Services**, não .NET. A Microsoft
costuma lançar novos modelos, features e SDKs de AI/ML em Python primeiro,
com Java e .NET seguindo 1-6 meses depois. Isso vale para:

- `azure-ai-inference` (GA em Python, ainda BETA em Java e .NET em abr/2026)
- Novas features do Azure OpenAI (structured outputs, prompt caching, etc.)
- Integrações com modelos de terceiros no Foundry (Mistral, Llama, Cohere)
- SDK `instructor` / `pydantic` para structured output — sem equivalente
  oficial em Java ou .NET

Para Azure *core* services (Storage, Compute, Service Bus), .NET é sim a
referência. Mas para **AI especificamente**, a ordem é Python → .NET → Java.
Isso é um argumento material a favor de manter Python (ver ADR-001).

## PDF / OCR auxiliar

O Python usa `PyMuPDF` (MuPDF bindings) para converter PDF→PNG 300 DPI quando
o Document Intelligence falha e precisa cair pro Vision Read.

| Necessidade         | Java                                           | .NET                                                 |
| ------------------- | ---------------------------------------------- | ---------------------------------------------------- |
| PDF → imagem (PNG)  | **PDFBox** (Apache, GA, maduro há 15 anos)     | **Docnet.Core** (3P MuPDF wrapper) ou **PDFium.NET** |
| PDF parsing         | Apache PDFBox, iText 7                         | iText 7 (AGPL), PdfPig (MIT)                         |
| Watermark/fontes    | PDFBox                                         | PdfPig                                               |

Java ganha em maturidade de libs PDF (PDFBox é o padrão de facto no mundo
enterprise). .NET depende de wrappers C++ ou ports. **Vantagem Java,
pequena**, já que a conversão PDF→PNG é uma operação simples e ambos
resolvem sem custo significativo de dev.

## OIDC / Auth BFF

Substitui `authlib` Python + `itsdangerous` para sessão.

| Necessidade                | Java                                                                       | .NET                                                                      |
| -------------------------- | -------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| OIDC Authorization Code    | **Spring Security OAuth2 Client** (GA, padrão-ouro da indústria)           | **ASP.NET Core `AddOpenIdConnect`** (GA, nativo do framework)             |
| Session cookies            | Spring Session                                                             | ASP.NET Core DataProtection + Cookie Auth                                 |
| JWT validation (API)       | Spring Security Resource Server                                            | ASP.NET Core `AddJwtBearer`                                               |
| JWKS refresh automático    | Spring Security (nativo)                                                   | ASP.NET Core (nativo)                                                     |
| Logout RP-Initiated        | Spring Security OIDC (nativo com `OidcClientInitiatedLogoutSuccessHandler`) | ASP.NET Core (nativo, `SignOutScheme = OpenIdConnectDefaults`)            |

**Empate técnico.** Ambos são absurdamente mais maduros que o BFF manual em
Python atual — a reescrita na prática *simplifica* o código de auth em
qualquer um dos dois.

## Redis (schema store)

| Necessidade       | Java                         | .NET                                |
| ----------------- | ---------------------------- | ----------------------------------- |
| Cliente Redis     | **Lettuce** (async, padrão) ou Jedis | **StackExchange.Redis** (GA, padrão) |
| Serialização JSON | Jackson                      | System.Text.Json                    |

**Empate.**

## OpenTelemetry + Application Insights

| Necessidade                | Java                                                                        | .NET                                                                  |
| -------------------------- | --------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| Auto-instrumentation HTTP  | `applicationinsights-java` agent (zero-code via JVM argument)               | `Azure.Monitor.OpenTelemetry.AspNetCore` (uma linha de startup)       |
| Métricas custom            | Micrometer + OTel SDK                                                       | `System.Diagnostics.Metrics`                                          |
| Exporter Azure Monitor     | Integrado ao agent                                                          | Integrado ao distro                                                   |

Java tem uma **vantagem de zero-code instrumentation**: o agent `.jar`
instrumenta HTTP, JDBC, Redis, Spring, JVM metrics *sem tocar no código*.
.NET precisa de algumas linhas de setup no `Program.cs` mas cobre o mesmo.
**Vantagem Java, pequena.**

---

## Placar consolidado

| Dimensão                         | Java | .NET | Nota                                                     |
| -------------------------------- | ---- | ---- | -------------------------------------------------------- |
| Azure Document Intelligence      | 2    | 2    | Paridade GA                                              |
| Azure Vision                     | 2    | 2    | Paridade GA                                              |
| Azure Text Analytics for Health  | 2    | 2    | Paridade GA                                              |
| Azure OpenAI / Foundry LLM       | 2    | 2    | .NET recebe atualizações ~1-3 meses antes                |
| Managed Identity                 | 2    | 2    | Paridade GA                                              |
| PDF → Imagem (fallback OCR)      | 2    | 1    | PDFBox é padrão enterprise, .NET depende de wrapper 3P   |
| OIDC BFF (Authorization Code)    | 2    | 2    | Spring Security e ASP.NET Core são paridade              |
| Redis client                     | 2    | 2    | Paridade                                                 |
| OTel auto-instrumentation        | 2    | 2    | Java tem vantagem de zero-code via agent                 |
| **Total técnico (máx 18)**       | **18** | **17** | **Java vence por 1 ponto em libs PDF**                   |

**Conclusão técnica:** empate virtual. Ambos os stacks cobrem 100% dos
requisitos do `pdf-health-data-extractor` com SDKs GA oficiais. A diferença
de 1 ponto vem da maturidade de PDFBox vs. wrappers .NET para manipulação
de PDF, que é um detalhe operacional mínimo (< 1 dev-day de trabalho extra
em qualquer um dos lados).

A decisão entre Java e .NET **não é uma decisão técnica** — é uma decisão
organizacional/de afinidade com o time.
