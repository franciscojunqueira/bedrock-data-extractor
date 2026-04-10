# 📄 Amazon Textract Integration (v2.0)

Esta versão implementa integração completa com **Amazon Textract** para extração superior de texto e dados estruturados de documentos PDF.

## 🆚 Textract vs OCR Tradicional

### Amazon Textract
- ✅ **Entende estrutura** do documento (layout, hierarquia)
- ✅ **Detecta tabelas** automaticamente e preserva estrutura
- ✅ **Extrai formulários** com pares chave-valor
- ✅ **Alta precisão** em documentos escaneados e complexos
- ✅ **Mantém contexto** entre campos relacionados
- ❌ **Custo** por página processada (~$0.0015/página)

### OCR Tradicional (Tesseract)
- ✅ **Gratuito** e open-source
- ✅ **Rápido** para documentos simples
- ❌ **Não entende estrutura** do documento
- ❌ **Perde contexto** entre campos
- ❌ **Menor precisão** em documentos complexos
- ❌ **Não detecta tabelas** automaticamente

## 🔄 Estratégia de Fallback Cascata

A aplicação usa uma estratégia inteligente de fallback:

```
1. Amazon Textract (se habilitado)
   ↓ (falha ou desabilitado)
2. pypdf (PDFs nativos)
   ↓ (texto insuficiente)
3. OCR Tesseract (fallback final)
```

## ⚙️ Configuração

### 1. Habilitar/Desabilitar Textract

Edite o arquivo `.env`:

```bash
# Usar Textract (recomendado para produção)
USE_TEXTRACT=true

# Desabilitar Textract (usar pypdf + OCR)
USE_TEXTRACT=false
```

### 2. Permissões IAM Necessárias

Adicione à política IAM do usuário:

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "textract:DetectDocumentText",
                "textract:AnalyzeDocument"
            ],
            "Resource": "*"
        }
    ]
}
```

**Via AWS CLI:**

```bash
aws iam put-user-policy \
  --user-name seu-usuario \
  --policy-name TextractAccessPolicy \
  --policy-document '{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "textract:DetectDocumentText",
                "textract:AnalyzeDocument"
            ],
            "Resource": "*"
        }
    ]
}'
```

## 💰 Custos

### Amazon Textract Pricing (us-east-1)

| Operação | Preço por página |
|----------|------------------|
| `DetectDocumentText` | $0.0015 |
| `AnalyzeDocument` (Forms) | $0.05 |
| `AnalyzeDocument` (Tables) | $0.015 |

**Exemplo de custo:**
- 1.000 páginas/mês com `DetectDocumentText`: **~$1.50/mês**
- 1.000 páginas/mês com análise de formulários: **~$50/mês**

💡 **Dica:** Use Textract apenas quando necessário e mantenha fallback para OCR gratuito.

## 🚀 Funcionalidades Implementadas

### Extração Básica de Texto

```python
from app.textract_client import extract_text_with_textract

text = extract_text_with_textract(pdf_bytes)
# Retorna: string com texto completo
```

### Extração de Dados Estruturados

```python
from app.textract_client import extract_structured_data_with_textract

data = extract_structured_data_with_textract(pdf_bytes)
# Retorna: {
#   'key_values': {'Campo': 'Valor', ...},
#   'tables': [[cel1, cel2], [cel3, cel4], ...],
#   'raw_text': 'texto completo...'
# }
```

## 📊 Vantagens para Documentos Médicos

### ✅ Melhor extração de:
- **Guias TISS** - Detecta campos estruturados automaticamente
- **Tabelas de procedimentos** - Preserva estrutura de linhas/colunas
- **Formulários** - Identifica pares chave-valor
- **Documentos escaneados** - Alta precisão mesmo em baixa qualidade

### Exemplo: Tabela de Procedimentos

**Com Textract:**
```json
{
  "tables": [
    ["Código TUSS", "Procedimento", "Quantidade", "Valor"],
    ["40813363", "Infiltração foraminal", "1", "R$ 66.000,00"],
    ["81050760093", "Cânula NST Plus", "2", "R$ 23.800,00"]
  ]
}
```

**Com OCR tradicional:**
```
Código TUSS Procedimento Quantidade Valor
40813363 Infiltração foraminal 1 R$ 66.000,00
81050760093 Cânula NST Plus 2 R$ 23.800,00
```
*(perde estrutura de tabela)*

## 🔍 Como Testar

### 1. Habilitar Textract

```bash
export USE_TEXTRACT=true
```

### 2. Executar aplicação

```bash
uvicorn app.main:app --reload --port 8787
```

### 3. Verificar logs

Ao processar um PDF, você verá:

```
📄 Usando Amazon Textract para extração...
✓ Textract extraiu 4250 caracteres
```

### 4. Desabilitar para comparar

```bash
export USE_TEXTRACT=false
uvicorn app.main:app --reload --port 8787
```

Você verá o fallback:

```
⚠ pypdf extraiu pouco texto, usando OCR...
  Processando página 1/3 com OCR...
✓ Texto extraído com OCR: 4156 caracteres
```

## 🐛 Troubleshooting

### Erro: "AccessDeniedException"

**Causa:** Usuário IAM não tem permissões para Textract

**Solução:** Adicione política TextractAccessPolicy (ver seção Permissões)

### Erro: "Documentos > 5MB requerem upload para S3"

**Causa:** API síncrona do Textract tem limite de 5MB

**Solução:** 
- Use PDFs menores
- Ou implemente API assíncrona com S3 (roadmap futuro)
- Ou fallback para OCR será usado automaticamente

### Textract retorna texto vazio

**Causa:** Documento pode estar corrompido ou em formato não suportado

**Solução:** Verifique se o PDF é válido e não está protegido por senha

## 🔮 Próximas Implementações

- [ ] **API Assíncrona** - Suporte a documentos > 5MB via S3
- [ ] **Análise de Assinaturas** - Detectar assinaturas digitais e manuscritas
- [ ] **Queries** - Usar Textract Queries para perguntas específicas
- [ ] **Cache de Resultados** - Evitar reprocessar mesmo documento
- [ ] **Análise de Custos** - Dashboard de custos por documento

## 📚 Referências

- [Amazon Textract Documentation](https://docs.aws.amazon.com/textract/)
- [Textract API Reference](https://docs.aws.amazon.com/textract/latest/dg/API_Reference.html)
- [Textract Best Practices](https://docs.aws.amazon.com/textract/latest/dg/best-practices.html)
- [Pricing Calculator](https://calculator.aws/#/addService/Textract)

---

**Versão:** 2.0  
**Data:** 2025-11-20  
**Autor:** Francisco Junqueira
