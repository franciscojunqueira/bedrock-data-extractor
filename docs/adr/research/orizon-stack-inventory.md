# Inventário do stack padrão Orizon

Contexto: subsídio para [ADR-001](../ADR-001-stack-migration-feasibility.md).

## Fonte

Confirmação direta do product/tech owner interno durante a sessão de
planejamento do estudo de viabilidade (abril/2026). Não houve inspeção
automatizada de repositórios porque dois stacks são reconhecidamente
"oficiais" e coexistem por razões históricas.

## Stacks padrão reconhecidos

| Camada   | Opção A                    | Opção B         |
| -------- | -------------------------- | --------------- |
| Backend  | **Java Spring Boot**       | **C# .NET 8**   |
| Frontend | **Angular** (únicoframework) | Angular         |
| Runtime  | OpenShift (UBI base images)| OpenShift (UBI) |
| Auth     | RHSSO / Keycloak (OIDC)    | RHSSO (OIDC)    |
| API Gw   | Red Hat 3scale             | Red Hat 3scale  |

## Consequências para o ADR

- **Go, Node.js/NestJS, Kotlin/Ktor, React/Next.js, HTMX/SvelteKit estão fora**
  do escopo — não são stacks institucionais.
- A análise de candidatos reduz a **2 backends × 1 frontend = 2 combinações**.
- Ambas as combinações já têm golden image UBI aprovada e libs corporativas
  maduras — o fator organizacional (pool de devs, tooling compartilhado)
  empata entre elas.
- A decisão recai **exclusivamente em fatores técnicos**: maturidade dos SDKs
  Azure AI e esforço relativo de reescrita.

## Projetos de referência

Não há um projeto de referência "canônico" único para OIDC/Azure AI na Orizon
que sirva de proxy. A análise do ADR se baseia em documentação oficial dos
SDKs e benchmarks públicos, não em inspeção de repositório interno.
