# 📚 Documentação - AWS Bedrock PDF to Form (v3.0)

## Índice

Esta pasta contém toda a documentação técnica do projeto.

---

## 🏗️ Arquitetura e Design

### [ARCHITECTURE.md](./ARCHITECTURE.md)
Documentação completa da arquitetura, fluxos de dados e componentes do sistema.

**Conteúdo:**
- Visão geral da arquitetura
- Fluxo de processamento completo (4 etapas)
- Arquitetura de componentes em camadas
- Fluxos detalhados: Textract, OCR, Bedrock LLM
- Segurança e autenticação AWS
- Métricas e observabilidade
- Estrutura de dados (entrada/saída JSON)
- Opções de deployment

---

## 🔄 Migração e Atualizações

### [MIGRATION_V3.md](./MIGRATION_V3.md)
Guia completo de migração da versão 2.0 para 3.0.

**Conteúdo:**
- Comparação v2.0 vs v3.0
- Benefícios da nova arquitetura AWS-native
- Passos de migração (4 etapas)
- Atualização de dependências e variáveis de ambiente
- Troubleshooting
- Estimativa de custos
- Notas de release v3.0

**⚡ Principais mudanças:**
- ❌ Remove: Tesseract OCR, Poppler, pdf2image, Pillow
- ✅ Adiciona: AWS Fallback Stack (Textract Async, Rekognition, Comprehend Medical)
- 📉 Redução: 90% no tamanho das dependências (~150MB → ~15MB)
- 📈 Aumento: Suporte a PDFs até 500MB (vs 5MB antes)

---

## 🔬 Serviços AWS

### [TEXTRACT.md](./TEXTRACT.md)
Guia técnico do Amazon Textract e estratégias de extração de PDF.

**Conteúdo:**
- Por que usar Textract
- Como funciona (detect vs analyze)
- Quando usar sync vs async
- Estratégia de fallback para PDFs não suportados
- Custos e limites
- Exemplos de código

### [COMPREHEND_MEDICAL_GUIDE.md](./COMPREHEND_MEDICAL_GUIDE.md)
Guia completo do Amazon Comprehend Medical para documentos médicos.

**Conteúdo:**
- Por que usar Comprehend Medical
- O que ele detecta (6 categorias de entidades)
- Como funciona na stack
- Exemplo real de uso
- Como habilitar e configurar
- Como testar
- Análise de custo vs benefício
- Quando usar vs não usar
- Validação de precisão (+25% em dados médicos)
- Compliance HIPAA/LGPD

### [BEDROCK_SETUP.md](./BEDROCK_SETUP.md)
Guia de configuração do Amazon Bedrock e resolução de problemas.

**Conteúdo:**
- Diagnóstico de erros (AccessDeniedException, etc)
- Passo a passo para habilitar modelos
- Verificação de permissões IAM
- Testes de acesso aos modelos
- Modelos alternativos (Amazon Titan)
- Checklist de configuração
- Troubleshooting completo

---

## 📊 Comparativos e Análises

### [REKOGNITION_VS_TEXTRACT_COMPARISON.md](./REKOGNITION_VS_TEXTRACT_COMPARISON.md)
Análise comparativa detalhada: Rekognition vs Textract PNG.

**Conteúdo:**
- 3 cenários de teste (A, B, C)
- Resultados detalhados de cada teste
- Comparação lado a lado (métricas)
- Comprehend Medical: entidades detectadas
- Análise de casos de uso
- Recomendações práticas por tipo de documento
- Análise de custo (100 docs/mês)
- Testes de qualidade e robustez
- Fluxo de decisão automático
- Configuração final recomendada

**🎯 Conclusão Principal:**
- Para **documentos médicos**: `USE_REKOGNITION=false` (Textract PNG)
  - +66% caracteres extraídos
  - +87% entidades médicas detectadas
  - Detecta medicamentos, diagnósticos, exames
- Para **documentos gerais**: `USE_REKOGNITION=true` (Rekognition)
  - 33% mais barato
  - 33% mais rápido

---

## 🚀 Início Rápido

### Leitura Recomendada (ordem):

1. **[ARCHITECTURE.md](./ARCHITECTURE.md)** - Entenda a arquitetura geral
2. **[MIGRATION_V3.md](./MIGRATION_V3.md)** - Configure o ambiente
3. **[BEDROCK_SETUP.md](./BEDROCK_SETUP.md)** - Configure Bedrock
4. **[REKOGNITION_VS_TEXTRACT_COMPARISON.md](./REKOGNITION_VS_TEXTRACT_COMPARISON.md)** - Escolha a melhor configuração
5. **[COMPREHEND_MEDICAL_GUIDE.md](./COMPREHEND_MEDICAL_GUIDE.md)** - Opcional, para documentos médicos

### Para Desenvolvedores:

- **Arquitetura**: [ARCHITECTURE.md](./ARCHITECTURE.md)
- **Setup AWS**: [BEDROCK_SETUP.md](./BEDROCK_SETUP.md)
- **Extração de PDF**: [TEXTRACT.md](./TEXTRACT.md)

### Para Operações:

- **Migração**: [MIGRATION_V3.md](./MIGRATION_V3.md)
- **Custos**: [REKOGNITION_VS_TEXTRACT_COMPARISON.md](./REKOGNITION_VS_TEXTRACT_COMPARISON.md)
- **Troubleshooting**: [BEDROCK_SETUP.md](./BEDROCK_SETUP.md)

### Para Uso Médico:

- **Comprehend Medical**: [COMPREHEND_MEDICAL_GUIDE.md](./COMPREHEND_MEDICAL_GUIDE.md)
- **Comparativo**: [REKOGNITION_VS_TEXTRACT_COMPARISON.md](./REKOGNITION_VS_TEXTRACT_COMPARISON.md)

---

## 📈 Métricas e Benchmarks

### Performance (PDF escaneado 3 páginas):
- **Textract Sync**: 1-2s (falha em PDFs escaneados)
- **pypdf**: <100ms (apenas PDFs nativos)
- **Textract PNG**: ~10s (alta qualidade, +66% texto)
- **Rekognition**: ~8s (boa qualidade, mais rápido)
- **Comprehend Medical**: +2s (detecção de entidades)
- **Bedrock Claude**: 3-5s (extração estruturada)

### Custos (100 documentos/mês, 3 páginas cada):
- **Textract**: $0.45/mês
- **Rekognition**: $0.30/mês
- **Comprehend Medical**: $0.25-$0.41/mês
- **Bedrock**: Variável (depende do modelo)
- **Total estimado**: $0.55-$0.86/mês

### Qualidade (PDF escaneado):
- **Rekognition**: 2,486 caracteres, 48 entidades médicas
- **Textract PNG**: 4,119 caracteres, 90 entidades médicas (+87%)
- **pypdf (nativo)**: 18,360 caracteres (texto perfeito)

---

## 🔧 Configurações Recomendadas

### Documentos Médicos (Guias TISS, Receitas, Laudos):
```bash
USE_TEXTRACT=true
USE_REKOGNITION=false  # Textract PNG (maior qualidade)
USE_COMPREHEND_MEDICAL=true  # Detecção de entidades médicas
```

### Documentos Gerais:
```bash
USE_TEXTRACT=true
USE_REKOGNITION=true  # Mais rápido e barato
USE_COMPREHEND_MEDICAL=false
```

### PDFs Nativos (com texto):
```bash
USE_TEXTRACT=true
# Não importa Rekognition, pypdf será usado (grátis e instantâneo)
```

---

## 🆘 Suporte e Troubleshooting

### Problemas Comuns:

1. **AccessDeniedException no Bedrock**
   → Ver: [BEDROCK_SETUP.md](./BEDROCK_SETUP.md#troubleshooting)

2. **Textract falha com UnsupportedDocumentException**
   → Ver: [TEXTRACT.md](./TEXTRACT.md) e [REKOGNITION_VS_TEXTRACT_COMPARISON.md](./REKOGNITION_VS_TEXTRACT_COMPARISON.md)

3. **Comprehend Medical não detecta entidades**
   → Ver: [COMPREHEND_MEDICAL_GUIDE.md](./COMPREHEND_MEDICAL_GUIDE.md#troubleshooting)

4. **Custo muito alto**
   → Ver: [REKOGNITION_VS_TEXTRACT_COMPARISON.md](./REKOGNITION_VS_TEXTRACT_COMPARISON.md#análise-de-custo)

---

## 📞 Contato

**Autor**: Francisco Junqueira  
**Versão**: 3.0  
**Data**: 2025-11-20  
**Licença**: MIT

---

## 🔄 Histórico de Versões

### v3.0 (2025-11-20)
- ✅ Arquitetura 100% AWS-native
- ✅ Remove OCR local (Tesseract, Poppler)
- ✅ Adiciona Comprehend Medical
- ✅ Redução de 90% nas dependências
- ✅ Suporte a PDFs até 500MB

### v2.0 (anterior)
- Textract + pypdf + OCR local
- Dependências pesadas (~150MB)
- Limite 5MB

---

**Status**: ✅ Documentação completa e atualizada
