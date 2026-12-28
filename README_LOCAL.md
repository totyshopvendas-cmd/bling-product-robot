# TotyShop — Painel Local no Windows (sem Emergent)

Este guia explica, em passos simples, como rodar o painel **TotyShop** no seu próprio PC Windows.
Não precisa de hospedagem paga, MongoDB instalado nem da Emergent. O banco de dados local, o
navegador do robô (Edge/Chrome do Windows ou Chromium) e o painel ficam dentro da pasta do projeto.

## 1. O que você precisa

- Windows 10 ou 11 com internet (só na primeira vez, para baixar as dependências Python).
- **Python 3.11**. O `INICIAR_TOTYSHOP.bat` tenta instalar sozinho pelo `winget`; se não conseguir,
  ele mostra os links oficiais para instalar manualmente. No instalador do Python, marque
  **"Add python.exe to PATH"**.
- **Node.js LTS** é necessário apenas se o painel precisar ser remontado (o pacote já vem com o
  painel pronto em `frontend\build`). Se o build já estiver pronto, o `.bat` não pede Node.
- Uma pasta para o projeto, por exemplo `C:\TotyShop`
  (evite OneDrive/Área de Trabalho sincronizada).

## 2. Como iniciar

1. Dê **dois cliques** em **`INICIAR_TOTYSHOP.bat`**.
2. Na primeira vez, ele vai (pode levar alguns minutos):
   - criar o ambiente Python (`backend\.venv`) e instalar as dependências;
   - detectar **Edge/Chrome** do Windows (ou baixar o Chromium em `tools\ms-playwright` se não houver);
   - usar o painel React já montado em `frontend\build` (só remonta se estiver ausente/desatualizado);
   - iniciar o servidor e abrir o navegador em **http://127.0.0.1:8000**.
3. Nas próximas vezes, basta dar dois cliques no mesmo arquivo. O navegador abre sozinho.
4. **Não feche a janela preta** enquanto estiver usando. Pode minimizar. Para desligar,
   feche a janela preta.

> O banco de dados local usa um arquivo JSON em `backend\data\local_db.json` (não precisa de
> MongoDB). Os dados são gravados a cada 10 segundos e ao desligar o painel.

### Atualizando para uma versão nova do ZIP

1. Feche o painel (feche a janela preta).
2. Faça um **Backup** em Configurações → Backup dos dados (recomendado).
3. Extraia o ZIP novo **em cima da pasta antiga**, mantendo `backend\data`, `backend\.secrets`
   e `backend\.env`. O `.bat` atualiza as dependências quando `backend\requirements.txt` muda e
   remonta o painel quando o build é de uma versão antiga.
4. Se a sua tabela de preços era personalizada, confira em **Tabela de Preços** e reimporte o
   arquivo/backup se necessário.

## 3. Configurar as chaves pelo painel (recomendado)

Abra o painel em **http://127.0.0.1:8000** e vá em **Configurações** (menu lateral).

### Inteligência Artificial

1. Role até **Inteligência Artificial**.
2. Cole **uma** chave (basta uma):
   - **Anthropic (Claude)** — recomendada para textos: https://console.anthropic.com
   - **OpenAI** — textos, imagens e voz dos Shorts: https://platform.openai.com
   - **Google Gemini** — textos e imagens "Nano Banana": https://aistudio.google.com
   - **OpenRouter** — uma chave para vários modelos: https://openrouter.ai
3. Clique em **Salvar chaves** e depois em **Testar**.
4. As chaves ficam guardadas só neste PC, em `backend\.secrets\ai_keys.json` (fora do Git).

Também é possível colocar as chaves no arquivo `backend\.env` (veja `backend\.env.example`),
mas o painel é mais simples.

### Bling

1. No Bling, crie/abra seu aplicativo em **Central de Extensões → Área do Integrador**.
2. Copie o **Client ID** e o **Client Secret**.
3. No painel, em **Configurações → Bling**, cole os dois e clique em **Salvar credenciais**.
4. Copie o **Link de redirecionamento** mostrado no painel
   (`http://127.0.0.1:8000/api/bling/callback`) e cadastre exatamente igual no aplicativo Bling.
5. Clique em **Conectar Bling**, autorize no site do Bling e volte ao painel.

### JohnDrop

1. Em **Configurações → Fornecedor JohnDrop**, informe o e-mail e a senha usados no
   `app.jonhdrop.com.br`.
2. Clique em **Salvar Credenciais**.

### Senha do painel (opcional)

No uso local, deixe `APP_PASSWORD=` vazio no `backend\.env`. Só use senha se for expor o
painel na internet.

## 4. Tabela de preços

- O pacote já inclui a tabela oficial pré-carregada em `data\pricing_table.json` (99.901 linhas,
  custo de R$ 1,00 a R$ 1.000,00). Ela é carregada automaticamente ao abrir o painel.
- Em **Tabela de Preços** você pode importar `.xlsx` (aba "Tabela de Preços") ou `.csv`
  separado por `;`, com as colunas `Custo do Catálogo; Preço da Loja; Preço de Venda`.
- Arquivos `.xls` antigos não são suportados: salve como `.xlsx` ou `.csv`.
- A tabela também é incluída no **Backup dos dados** (Configurações → Backup).

## 5. Onde ficam os dados

- Banco local: `backend\data\local_db.json`.
- Chaves e tokens guardados pelo painel: `backend\.secrets\`.
- Tabela de preços: `data\pricing_table.json`.
- Navegador do robô: Edge/Chrome do Windows ou `tools\ms-playwright`.
- Configuração: `backend\.env` (não compartilhe este arquivo; ele pode conter suas chaves).
- **Backup:** em Configurações → **Backup dos dados**, baixe um arquivo `.json` com tudo.
  Guarde uma cópia em pendrive/nuvem. Para restaurar, use o mesmo cartão.

## 6. Problemas comuns

- **A janela fecha ou mostra erro de Python:** instale manualmente o Python 3.11
  (marcando "Add python.exe to PATH"), depois rode o `.bat` de novo.
- **O painel não abre:** confira se a janela preta continua aberta e se não há outro
  programa usando a porta 8000. Feche-o e rode o `.bat` novamente.
- **Robô diz que o navegador não está pronto:** instale o Edge/Chrome (já vem no Windows) ou
  rode `python -m playwright install chromium` dentro de `backend` com o ambiente ativado
  (`backend\.venv\Scripts\activate.bat`).
- **Bling não conecta:** confira Client ID/Secret e se o Link de redirecionamento no Bling
  é exatamente `http://127.0.0.1:8000/api/bling/callback`.
- **IA não responde:** confira em Configurações → Inteligência Artificial se a chave está
  salva, clique em **Testar** e veja se há saldo/créditos no provedor escolhido.
- **Tabela de preços apareceu vazia:** confirme que `data\pricing_table.json` existe e
  reimporte a planilha em **Tabela de Preços** se necessário.
- **Quero usar em outro PC:** copie a pasta inteira (ou use o Backup) e rode o `.bat` no
  outro computador; as chaves salvas pelo painel ficam em `backend\.secrets\`.

## 7. Observações técnicas

- O backend FastAPI serve o painel React já montado em `frontend\build` e todas as rotas
  SPA no mesmo endereço `http://127.0.0.1:8000`.
- O código de IA próprio (`backend/ai_client.py`) substitui a chave da Emergent por chaves
  Anthropic/OpenAI/Gemini/OpenRouter do usuário, com fallback automático entre provedores.
- Se `MONGO_URL=memory://local` no `backend\.env`, o sistema usa um banco em memória persistido
  em arquivo JSON a cada 10 segundos.
- O robô usa o Edge/Chrome já instalado no Windows; se não houver nenhum, usa o Chromium em
  `tools\ms-playwright`.
