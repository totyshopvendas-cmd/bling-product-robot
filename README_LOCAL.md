# TotyShop — Painel Local no Windows (sem Emergent)

Este guia explica, em passos simples, como rodar o painel **TotyShop** no seu próprio PC Windows.
Não precisa de hospedagem paga nem da Emergent. O banco de dados (MongoDB portátil), o navegador
do robô (Chromium) e o painel ficam todos dentro da pasta do projeto.

## 1. O que você precisa

- Windows 10 ou 11 com internet (só na primeira vez, para baixar as dependências).
- **Python 3.11** e **Node.js LTS**. O `INICIAR_TOTYSHOP.bat` tenta instalar sozinho pelo
  `winget`; se não conseguir, ele mostra os links oficiais para instalar manualmente.
  No instalador do Python, marque **"Add python.exe to PATH"**.
- Uma pasta para o projeto, por exemplo `C:\TotyShop\bling-product-robot`
  (evite OneDrive/Área de Trabalho sincronizada).

## 2. Como iniciar

1. Dê **dois cliques** em **`INICIAR_TOTYSHOP.bat`**.
2. Na primeira vez, ele vai (pode levar alguns minutos):
   - criar o ambiente Python (`backend\.venv`) e instalar as dependências;
   - baixar o Chromium do robô em `tools\ms-playwright`;
   - baixar o MongoDB portátil em `tools\mongodb` e iniciar o banco com dados em `data\db`;
   - instalar as dependências do painel e montar o React (`frontend\build`);
   - iniciar o servidor e abrir o navegador em **http://127.0.0.1:8000**.
3. Nas próximas vezes, basta dar dois cliques no mesmo arquivo. O navegador abre sozinho.
4. **Não feche a janela preta** enquanto estiver usando. Pode minimizar. Para desligar,
   feche a janela preta.

> Se o download do MongoDB portátil falhar (internet bloqueada, etc.), o script inicia
> automaticamente no modo local em arquivo (`backend\data\local_db.json`). Funciona igual,
> só não usa o MongoDB.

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

## 4. Onde ficam os dados

- Banco MongoDB: pasta `data\db` (ou `backend\data\local_db.json` no modo arquivo).
- Chaves e tokens guardados pelo painel: `backend\.secrets\`.
- Chromium do robô: `tools\ms-playwright`.
- MongoDB portátil: `tools\mongodb`.
- Configuração: `backend\.env` (não compartilhe este arquivo; ele pode conter suas chaves).
- **Backup:** em Configurações → **Backup dos dados**, baixe um arquivo `.json` com tudo.
  Guarde uma cópia em pendrive/nuvem. Para restaurar, use o mesmo cartão.

## 5. Problemas comuns

- **A janela fecha ou mostra erro de Python/Node:** instale manualmente o Python 3.11
  (marcando "Add python.exe to PATH") e o Node.js LTS, depois rode o `.bat` de novo.
- **O painel não abre:** confira se a janela preta continua aberta e se não há outro
  programa usando a porta 8000. Feche-o e rode o `.bat` novamente.
- **Robô diz que o Chromium não está pronto:** aguarde o término do download na primeira
  execução ou rode `python -m playwright install chromium` dentro de `backend` com o
  ambiente ativado (`backend\.venv\Scripts\activate.bat`).
- **Bling não conecta:** confira Client ID/Secret e se o Link de redirecionamento no Bling
  é exatamente `http://127.0.0.1:8000/api/bling/callback`.
- **IA não responde:** confira em Configurações → Inteligência Artificial se a chave está
  salva, clique em **Testar** e veja se há saldo/créditos no provedor escolhido.
- **Quero usar em outro PC:** copie a pasta inteira (ou use o Backup) e rode o `.bat` no
  outro computador; as chaves salvas pelo painel ficam em `backend\.secrets\`.

## 6. Observações técnicas

- O backend FastAPI serve o painel React já montado em `frontend\build` e todas as rotas
  SPA no mesmo endereço `http://127.0.0.1:8000`.
- O código de IA próprio (`backend/ai_client.py`) substitui a chave da Emergent por chaves
  Anthropic/OpenAI/Gemini/OpenRouter do usuário, com fallback automático entre provedores.
- Se `MONGO_URL=memory://local` no `backend\.env`, o sistema usa um banco em memória
  persistido em arquivo JSON a cada 10 segundos.
