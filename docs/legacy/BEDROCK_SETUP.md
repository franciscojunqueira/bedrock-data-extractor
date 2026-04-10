# 🚀 Configuração Amazon Bedrock

## Problema Atual

```
✗ Claude 3 Sonnet: AccessDeniedException (modelo não habilitado)
✗ Llama 3 70B: JSON parsing error (modelo não habilitado/configurado)
✗ Llama 3 8B: JSON parsing error (modelo não habilitado/configurado)
```

---

## 📋 Passo a Passo para Corrigir

### 1️⃣ Verificar Modelos Disponíveis

```bash
# Configure suas credenciais AWS
export AWS_ACCESS_KEY_ID=your_access_key_here
export AWS_SECRET_ACCESS_KEY=your_secret_key_here
export AWS_REGION=us-east-1

aws bedrock list-foundation-models \
  --region us-east-1 \
  --query 'modelSummaries[?modelLifecycle.status==`ACTIVE`].[modelId, modelName]' \
  --output table
```

Isso mostrará quais modelos estão **disponíveis** na região.

### 2️⃣ Verificar Quais Modelos Têm Acesso

```bash
aws bedrock get-foundation-model-availability \
  --model-identifier anthropic.claude-3-sonnet-20240229-v1:0 \
  --region us-east-1 2>&1
```

Se retornar erro, o modelo não está habilitado.

### 3️⃣ Habilitar Modelos no Console AWS

**Via Console Web** (recomendado):

1. Acesse: https://console.aws.amazon.com/bedrock/
2. Vá para: **Model access** (menu lateral esquerdo)
3. Clique em: **Manage model access** (botão laranja)
4. Habilite os modelos:
   - ✅ **Claude 3 Sonnet** (Anthropic)
   - ✅ **Llama 3.1 8B Instruct** (Meta)
   - ✅ **Llama 3.1 70B Instruct** (Meta)
5. Clique em: **Request model access**
6. Aguarde aprovação (~1-5 minutos)

**Importante**: 
- Modelos Claude requerem aceitar termos da Anthropic
- Modelos Meta requerem aceitar termos da Meta

### 4️⃣ Verificar Permissões IAM

Seu usuário precisa dessas permissões:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream"
      ],
      "Resource": [
        "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-3-sonnet-20240229-v1:0",
        "arn:aws:bedrock:us-east-1::foundation-model/meta.llama3-70b-instruct-v1:0",
        "arn:aws:bedrock:us-east-1::foundation-model/meta.llama3-8b-instruct-v1:0"
      ]
    }
  ]
}
```

Verificar via CLI:
```bash
aws iam get-user-policy \
  --user-name your-iam-username \
  --policy-name BedrockAccess
```

---

## 🧪 Testar Acesso aos Modelos

### Teste Claude 3 Sonnet:

```bash
aws bedrock-runtime invoke-model \
  --model-id anthropic.claude-3-sonnet-20240229-v1:0 \
  --region us-east-1 \
  --body '{"anthropic_version":"bedrock-2023-05-31","max_tokens":100,"messages":[{"role":"user","content":"Olá"}]}' \
  /tmp/response.json && cat /tmp/response.json
```

**Resultado esperado**: JSON com resposta do modelo

**Se der erro**: Modelo não habilitado ou sem permissão

### Teste Llama 3 8B:

```bash
aws bedrock-runtime invoke-model \
  --model-id meta.llama3-8b-instruct-v1:0 \
  --region us-east-1 \
  --body '{"prompt":"Olá","max_gen_len":100}' \
  /tmp/response.json && cat /tmp/response.json
```

---

## 🔄 Modelos Alternativos (se Claude/Llama não funcionarem)

Se você não conseguir acesso aos modelos acima, pode usar:

### **Amazon Titan Text G1 - Express**
- Modelo da própria AWS
- Sempre disponível (não requer aprovação)
- Menor qualidade que Claude, mas funcional

Edite `app/bedrock_client.py`:

```python
models = [
    {
        "id": "amazon.titan-text-express-v1",
        "name": "Amazon Titan Express",
        "type": "amazon"
    },
    # ... outros modelos
]
```

E adicione o handler:
```python
elif model['type'] == 'amazon':
    response = bedrock.invoke_model(
        modelId=model['id'],
        contentType="application/json",
        accept="application/json",
        body=json.dumps({
            "inputText": prompt,
            "textGenerationConfig": {
                "maxTokenCount": 4000,
                "temperature": 0.1
            }
        })
    )
    body = response["body"].read().decode("utf-8")
    result = json.loads(body)
    text_content = result.get("results", [{}])[0].get("outputText", "")
```

---

## 📊 Checklist de Configuração

- [ ] Acessar console Bedrock: https://console.aws.amazon.com/bedrock/
- [ ] Verificar região selecionada: **US East (N. Virginia)** us-east-1
- [ ] Ir para **Model access**
- [ ] Clicar **Manage model access**
- [ ] Habilitar modelos:
  - [ ] Claude 3 Sonnet (Anthropic)
  - [ ] Llama 3.1 8B (Meta)
  - [ ] Llama 3.1 70B (Meta)
- [ ] Aceitar termos de uso
- [ ] Clicar **Request model access**
- [ ] Aguardar status mudar para **Access granted** (verde)
- [ ] Verificar permissões IAM do usuário
- [ ] Testar modelo via CLI
- [ ] Reiniciar aplicação

---

## 🚨 Troubleshooting

### Erro: "Model access is denied"
**Solução**: Habilitar modelo no console Bedrock (passo 3)

### Erro: "Expecting value: line 1 column 1"
**Solução**: Modelo não está retornando resposta (não habilitado ou timeout)

### Erro: "ResourceNotFoundException"
**Solução**: ID do modelo incorreto ou não disponível na região

### Erro: "ThrottlingException"
**Solução**: Muitas requisições simultâneas, adicionar retry logic

---

## 💡 Dica: Verificar Status no Console

1. Acesse: https://us-east-1.console.aws.amazon.com/bedrock/home?region=us-east-1#/modelaccess
2. Veja coluna **Access status**:
   - 🟢 **Access granted** = OK, pode usar
   - 🟡 **In review** = Aguardando aprovação
   - 🔴 **Available** = Não solicitado ainda

---

## 📞 Suporte AWS

Se após seguir os passos ainda não funcionar:
- Abrir ticket no AWS Support
- Verificar se há restrições na conta (trial, etc)
- Confirmar que a região us-east-1 suporta os modelos

---

**Status Atual**:
- ✅ Comprehend Medical: Funcionando
- ✅ Textract: Funcionando
- ✅ Rekognition: Funcionando (quando habilitado)
- ❌ Bedrock Claude: Precisa habilitar
- ❌ Bedrock Llama: Precisa habilitar

**Ação Necessária**: Habilitar modelos no console Bedrock
