# RCA — Chromium `ETXTBSY` em produção (/dropper → "Capturar 5 produtos")

**Deployment:** bling-product-robot  ·  **Run (active/prod):** acae88a2-4d4d-4b78-978b-06edb1b173fb
**Frontend:** cloudflare (R2)  ·  **Modo:** diagnóstico read-only, SEM deploy, SEM writes, SEM iniciar robôs. Nenhum dado/estoque/produto alterado.
**Sintoma:** ao clicar "Capturar 5 produtos", `BrowserType.launch: spawn ETXTBSY ... /pw-browsers/chromium_headless_shell-1223/chrome-linux/headless_shell`. Processados/conferidos/falhas = 0.

---

## 1. Onde o erro realmente ocorre (origem da API confirmada)

Verificação do bundle JS **publicado em produção** (buscado da URL live):
- `GET https://bling-product-robot.emergent.host/` → `/static/js/main.64a639e1.js`
- URLs embutidas no bundle: **`https://bling-product-robot.emergent.host`** (backend) e `customer-assets.emergentagent.com` (CDN de assets).
- **NÃO há** nenhuma URL `*.preview.emergentagent.com` embutida.

Conclusão: **a hipótese de "frontend de produção compilado apontando para o preview" está DESCARTADA.** O `frontend/.env` do código-fonte traz `REACT_APP_BACKEND_URL=https://bling-product-robot.preview.emergentagent.com`, mas `build-frontend-artifacts.sh:53` faz `sed -i` reescrevendo qualquer `https://…preview….emergentagent.com` para o `BACKEND_URL` de produção antes do build. O bundle servido confirma a reescrita.

Portanto o `POST /api/dropper/scrape/start` da UI de produção vai para o **backend de produção**. Corroboração no banco de produção (`bling-product-robot-totyshop_automation`): `dropper_products` = **5 documentos** → a captura rodou de fato em produção. O registro HTTP429 (PRODDP2023) que estava só no Mongo do PREVIEW era de um teste no ambiente de preview, não um desvio de rota da produção. O incidente ETXTBSY é genuinamente no backend de produção. (Produção não tem coleção `dropper_runs`; a execução grava em `dropper_products` — não é causa do ETXTBSY.)

## 2. Causa-raiz do `ETXTBSY`

`ETXTBSY` ("text file busy") = o kernel recusa `exec()` de um arquivo que está **aberto para escrita por outro processo**. Aqui: o `headless_shell` é **executado enquanto um `playwright install chromium` concorrente ainda está escrevendo/extraindo esse mesmo binário**.

O Chromium é instalado em **runtime** na camada efêmera `/pw-browsers` (não é bakeado na imagem — confirmado pela RCA anterior e pelos logs de boot abaixo), então todo pod novo passa por uma janela de instalação. Existem **três instaladores não coordenados** e a prontidão é aferida apenas por `os.path.isfile`:

1. `server.py:_startup` (linha ~85-92): se `_find_chromium_binary()` é falso, dispara `subprocess.Popen([... playwright install chromium ...])` **fire-and-forget** (não espera terminar).
2. `server.py:/api/system/install-chromium` (linha ~137-149): outro `subprocess.Popen` fire-and-forget (a UI chama isso / faz polling de `/api/system/chromium-status`).
3. `johndrop_bot.py:_ensure_chromium_installed` (linha ~107): roda **sua própria** instalação (`asyncio.create_subprocess_exec … playwright install chromium`, espera até 300s). É chamada no início de **cada** launch: `_scrape_dropper_products` (dropper_bot.py:426-444, o caminho de "Capturar 5 produtos"), `dropper_capture.refresh_products`, `dropper_bot.py:668/731`, `stock_sync_bot`, etc.

**A corrida (sequência exata do ETXTBSY):**
- Pod novo → `_startup` dispara `Popen(playwright install)` em background.
- Usuário clica "Capturar 5 produtos" → `_scrape_dropper_products()` → `await _ensure_chromium_installed()`.
- `_ensure_chromium_installed` e `_find_chromium_binary` decidem "pronto" **apenas** com `os.path.isfile(expected)` (johndrop_bot.py:109-110, 91-92). O instalador do Playwright cria/extrai o `headless_shell`; o arquivo passa a existir (`isfile == True`) **enquanto o processo instalador ainda o mantém aberto para escrita** (extração/`chmod` não finalizados).
- `_ensure` retorna `True` imediatamente e `pw.chromium.launch(executable_path=_find_chromium_binary())` faz `exec()` do binário ainda em escrita → **`ETXTBSY`**.

**Ausência de coordenação (verificado):** `grep` por `flock|FileLock|\.lock|threading.Lock|asyncio.Lock|Semaphore` NÃO encontrou nenhum lock em torno da instalação do Chromium. Os únicos locks existentes (`_refresh_lock` em `johndrop_products`/`bling_service`, semáforos do Bling) são para outros fins. Os três instaladores concorrem livremente e nenhum verifica se o binário está totalmente gravado/fechado antes do launch.

### Evidências
- Logs de boot (run ativo, últimas 24h) — a instalação em runtime se repete a cada reinício (camada efêmera), mantendo a janela de corrida aberta:
  - `2026-11-07 23:59:54 WARNING server - Chromium ausente — instalando em background...`
  - `2026-11-08 00:00:31 WARNING server - Chromium ausente — instalando em background...`
  - `2026-11-08 00:02:18 WARNING server - Chromium ausente — instalando em background...`
- Caminho do screenshot `/pw-browsers/chromium_headless_shell-1223/chrome-linux/headless_shell` = exatamente o `_expected_chromium_path()` efêmero (`PLAYWRIGHT_BROWSERS_PATH=/pw-browsers`, versão 1223).
- Fonte: `server.py:87` e `:145` (`Popen` fire-and-forget) + `johndrop_bot.py:107-146` (`_ensure` por `isfile`) + `:91-92`/`:109` (checagem só por `isfile`).

**Não reproduzido em sandbox** (declaração honesta): o ETXTBSY é uma corrida de timing na camada efêmera `/pw-browsers` de produção, sem segredos nem DB no eph pod; a sandbox tem mais recursos e não recria a janela de concorrência. Causa provada por leitura de código + logs + caminho do binário, não por reprodução.

---

## 3. Correção recomendada (cirúrgica, no PREVIEW, por E1/main) — preservar instalação sob demanda e flags atuais

Objetivo: **nunca executar `headless_shell` enquanto um instalador o mantém aberto para escrita**, e **nunca rodar dois `playwright install` ao mesmo tempo**. Manter instalação sob demanda, `PLAYWRIGHT_BROWSERS_PATH=/pw-browsers`, `setdefault` no topo do `server.py`, `executable_path=_find_chromium_binary()` e os 8 launches intactos. NÃO tocar auth/lógica de negócio JohnDrop/variações/estoque.

1. **Lock único entre processos** para TODA instalação. Criar um `flock` (ex.: `/pw-browsers/.chromium-install.lock`) compartilhado pelos três pontos: `server._startup`, `/api/system/install-chromium` e `johndrop_bot._ensure_chromium_installed`. Apenas um `playwright install` por vez.

2. **O caminho de launch deve aguardar o instalador.** `_ensure_chromium_installed` deve **adquirir o mesmo lock (bloqueante)** antes de concluir "pronto". Se há instalação em andamento, espera ela terminar e só então revalida o binário — garante que nenhum launch ocorra com o binário aberto para escrita.

3. **Prontidão robusta (não confiar só em `os.path.isfile`).** Antes de retornar `True`/antes do launch, exigir: `os.access(path, os.X_OK)` **e** tamanho estável (tamanho inalterado por ~0,5–1s) **e** que nenhum instalador detenha o lock.

4. **Retry específico de ETXTBSY no launch** (defesa em profundidade): envolver os `pw.chromium.launch(...)` para, ao capturar exceção contendo `ETXTBSY`/`Text file busy`, aguardar backoff curto (ex.: 1s, 3–5 tentativas) e relançar. Barato e elimina a corrida residual.

5. **Startup sem fire-and-forget que corra com o request path:** manter a instalação no boot, mas sob o mesmo lock do item 1/2, de modo que o caminho de captura espere por ela (em vez de um `Popen` destacado que compete com `_ensure`).

Aplicar no preview, validar um "Capturar 5 produtos" em pod recém-iniciado (binário ausente) e então redeploy. Depois do fix + redeploy, a janela de concorrência deixa de produzir ETXTBSY.

---

## Resumo
- **Confirmado:** frontend de produção chama o backend de produção (bundle `main.64a639e1.js` embute só `…emergent.host`); captura rodou em prod (`dropper_products`=5). Hipótese preview-URL descartada.
- **Causa-raiz:** três instaladores de Chromium não coordenados (`server._startup` Popen, `/api/system/install-chromium` Popen, `johndrop_bot._ensure_chromium_installed`) + prontidão aferida só por `os.path.isfile` → `launch()` executa o `headless_shell` enquanto um `playwright install` concorrente ainda o grava → `ETXTBSY`. Sem nenhum lock (verificado).
- **Correção:** serializar instalações com flock único, fazer o launch aguardar o lock, validar prontidão de forma robusta (X_OK + tamanho estável), e retry em ETXTBSY. Code fix no preview → redeploy. Preservar instalação sob demanda e flags.
