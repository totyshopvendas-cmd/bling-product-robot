# TotyShop Automation — histórico de entregas

> Em 2026-11-06, o PRD anterior foi preservado integralmente aqui. Registros históricos podem conter decisões superadas; o estado governante está em `PRD.md` e `ROADMAP.md`.

## 2026-11-06 — continuação das três entregas
- Detector integrado em JohnDrop/Dropper com plano, guarda de produtos existentes, bloqueios por eixo, estoque explícito/esgotado e revisão de múltiplos eixos sem combinações comprovadas.
- Falhas de estoque agora propagam resultado parcial, avisos e pausa para revisão do worker; nenhuma repetição automática de cadastro parcial.
- Auditoria lista/detalhe/planilha de3SKUs reais: NCM presente no detalhe e exportado; achados GTIN/fiscal legado registrados sem correções automáticas.
- Nova fila `/exportar-produtos`: plataformas/lojas reais/todas, filtros, snapshots, pendências, parar/retomar, download por destino, sem publicação automática. Kwai/genérico não oficiais.
- Correções de template Shopee, eixos Modelo/Medida, saldo desconhecido vs0, origem das linhas, auditoria de filhos e células Magalu, metadados determinísticos nos downloads.
- Validação final:82testes iteration28 +19novos iteration29;62downloads e3SKUs reais; UI mobile/desktop sem cortes. Pequeno overlap SKU/horário mobile corrigido e verificado após iteration29.
- Writes externos MOCKADOS apenas nos testes; nenhum cadastro/importação/estoque/publicação real acionado. Build passou; produção não atualizada neste ciclo. Google/Gemini pendentes.

---
## PRD histórico até2026-10-30

## Problema Original
Automatizar cadastro de produtos do JohnDrop no Bling ERP + enriquecimento conforme manual TotyShop.

## Fluxo de Trabalho (alinhado ao manual)

### FASE 1: Robô JohnDrop
- Login automático, navega para "Produtos não cadastrados"
- Para cada produto: limpa SKU/título, busca preço na CSV, cadastra
- Bling recebe via sync passivo (TRAVA DE CONCORRÊNCIA: nada é editado via API até sync completar)

### FASE 2: Enriquecimento (após produto chegar ao Bling)
- **Descrição curta** SEO em parágrafos com `<b>negrito</b>`, sem marcas/EAN
- **Descrição complementar**: 8 bullets ≤150 chars, com negrito
- **Marca**: "Generico" (masculino — manual TotyShop)
- **Tipo Produção**: "T" (Terceiros)
- **Condição**: 1 (Novo)
- **GTIN** + **GTIN tributário**: zerados
- **Categoria**: SÓ existentes — manual proíbe criação de novas categorias pela IA
- **Fornecedor**: vinculado via POST `/produtos/fornecedores` com JONH VARIEDADES + ID JohnDrop + Custo
- **Variações** (cores/tamanhos): PATCH `/produtos/{id}` com `formato=V`, `actionEstoque=Z`, `variacoes=[]` → Bling cria automaticamente. Estoque distribuído igualmente (Regra Balanceada).
- **Imagens**: chegam pelo sync nativo JohnDrop→Bling (não precisamos extrair)

## Arquitetura
- **Backend**: FastAPI + MongoDB + Playwright + emergentintegrations
- **Frontend**: React + Shadcn + Tailwind (tema TotyShop laranja)
- **LLM**: Claude Haiku 4.5 via Emergent LLM Key
- **Bling API v3** OAuth 2.0

## Endpoints principais
- `POST /api/robot/start` — inicia bot Playwright
- `POST /api/bling/enrich` — enriquecimento manual de 1 SKU
- `POST /api/bling/enrich-bulk` — fila em lote
- `POST /api/bling/variations` — cria variações manualmente
- `GET /api/bling/products-with-status` — lista produtos com flag enriched
- `GET /api/system/chromium-status` — diagnóstico Chromium

## Funcionalidades validadas (31/05/2026)
- [x] Robô Playwright completo (login → catálogo → cadastro)
- [x] Auto-instalação Chromium dinâmica (qualquer versão)
- [x] Banner visual de status Chromium
- [x] Detecção e skip de SKU duplicado no JohnDrop
- [x] Descrição SEO + 8 bullets via LLM
- [x] Marca "Generico" + Tipo Produção "T" via PATCH
- [x] Categoria SÓ existentes (manual proibe criar novas)
- [x] Fornecedor JONH VARIEDADES vinculado via POST /produtos/fornecedores
- [x] Variações via PATCH com formato=V/actionEstoque=Z (fluxo único que Bling aceita)
- [x] Distribuição balanceada de estoque entre variações
- [x] Enriquecimento em lote com seleção + "todos não enriquecidos"
- [x] Job background com progresso ao vivo

## Validado em produção (KA-966 e Copo-260ComTampa)
- Marca: ✅ Generico
- Tipo Produção: ✅ T
- Fornecedor: ✅ JONH VARIEDADES com código JohnDrop 119689 e custo R$ 9,99
- Variações: ✅ 3 criadas (Cor:Rosa/Azul/Verde), estoque 10 cada (30 total ÷ 3)

## Atualizações 06/02/2026
### Correções
- **Estoque em produtos novos**: novo helper `_read_parent_stock_with_retry` em `bling_variations.py` faz polling do `/estoques/saldos` com até 6 tentativas × 10s (≈60s), evitando que o sync atrasado do JohnDrop→Bling resulte em variações com estoque zero.
- **Imagens em variações**: removido filtro indevido que descartava URLs S3 presigned do JohnDrop (`AWSAccessKeyId` / `X-Amz-Signature`). Imagens agora são copiadas para cada variação filha via `PATCH /produtos/{id}` com `midia.imagens.imagensURL`.
- Cleanup de código morto em `bling_variations.py` (função `fix_existing_variations` reescrita).

### Módulo Criar Anúncio
- Novo serviço `social_ad_service.py` (registrado em `/api/social/ad/*`)
- `GET /ad/products`: lista produtos enriquecidos elegíveis (filtra variações filhas)
- `POST /ad/generate`: gera imagem (Gemini Nano Banana 1080×1080) + copy (Claude Haiku 4.5) para anúncio. Retorna `draft_id`, URL absoluta da imagem, headline + caption.
- `GET /ad/asset/{id}.png`: serve a imagem gerada (armazenada em base64 no Mongo `social_ad_assets`)
- `POST /ad/publish`: publica simultaneamente no Instagram (2-step media + media_publish) e Facebook Page (`/photos`)
- `GET /ad/drafts`: histórico de anúncios gerados
- Frontend: nova página `/criar-anuncio` com fluxo seleção→briefing→preview→publicar

## Atualizações 13/02/2026 (P2 Backlog)

### YouTube Shorts (P2-d) ⭐ — IMPLEMENTADO
- Novo módulo `youtube_service.py` com pipeline completo:
  - **OAuth 2.0 Google**: endpoints `/youtube/credentials`, `/youtube/oauth/start` (redirect consent), `/youtube/oauth/callback` (captura refresh_token + channel info)
  - **TTS via Universal Key**: `OpenAITextToSpeech` (model tts-1, voz `nova`, formato MP3)
  - **Geração de vídeo 9:16 com ffmpeg**:
    - Imagem 1:1 do anúncio é padded para 1080x1920 com fundo borrado (boxblur=40)
    - Combina com áudio MP3 em MP4 (libx264, yuv420p, AAC 192k, 30fps)
  - **Upload resumable**: POST `/upload/youtube/v3/videos?uploadType=resumable` → PUT do binário → retorna video_id
  - **Refresh automático** de access_token via refresh_token salvo (válido permanentemente)
- Adicionado ao Setup Wizard com guia 3-passos (Google Cloud project + OAuth Client ID + Conectar)
- Adicionado checkbox no Criar Anúncio + resultado mostrado no preview
- Adicionado ao `social_onboarding`: check do status de credenciais + autorização
- ffmpeg instalado no container

### Códigos nas variações (SKU + sigla)
- `bling_variations.py`: cada variação criada agora recebe `codigo: <parent_sku>-<sigla>`
- Função `_variation_sigla()` mapeia 30+ cores/tamanhos comuns (Azul→AZ, Verde→VD, Branco→BR, Pequeno→P, etc.)
- Fallback para nomes desconhecidos: primeiros 2 caracteres alfanuméricos uppercase

### Correções enriquecimento (P0) ⭐
- **Bug crítico identificado**: o campo `descricao` no Bling está VAZIO após o JohnDrop sincronizar. Por isso o bulk re-enrichment perdia o texto bruto e nunca conseguia parsear as variações (cores/tamanhos).
- **Solução**: nova coleção MongoDB `product_raw` armazena o texto cru do JohnDrop indexado por SKU, persistido por `enrich_product_by_sku` no início de cada execução.
- Quando o bulk chama `_enrich_one` e o Bling retorna `descricao` vazio, o sistema consulta o `product_raw` e recupera o texto original — variações são corretamente parseadas e criadas.
- Removido o "skip já enriquecido" no bulk — agora o usuário pode forçar re-enrich para criar variações em produtos antigos.
- Novos endpoints para produtos pré-existentes (sem raw persistido):
  - `POST /api/bling/raw-description` salva manualmente o texto bruto de um SKU
  - `GET /api/bling/raw-description/{sku}` consulta se já existe
- "Limpar campos" no Enriquecimento Bling: após sucesso, o form é limpo automaticamente; também adicionado botão manual "Limpar campos".

### Setup Wizard de Redes Sociais (P0 — 07/02)
- Página `/setup-redes` com checklist visual + guia passo-a-passo
- Backend `GET /api/social/onboarding/status` agrega status de cada integração:
  - Meta: credenciais / token válido / página selecionada / IG vinculado
  - Pinterest: token funcional (detecta Sandbox) / board padrão
- UI: barra de progresso, próxima ação destacada, status colorido por item, guias expandíveis, banner "Pronto para publicar!" quando token+página OK
- Detecta token expirado e Pinterest Sandbox com instruções específicas para resolver

### 1. Republicação de drafts falhados
- Novo endpoint `POST /api/social/ad/republish/{draft_id}` que reusa imagem + caption gerados (sem custo de LLM/Nano Banana) e re-executa o flow de publicação Meta + Pinterest
- Botão "Republicar" aparece no histórico de drafts (Criar Anúncio) para itens com status `failed` ou `draft`
- Caso de uso: usuário renovou o token Meta — agora basta clicar Republicar nos drafts antigos sem regerar nada

### 2. Geração + agendamento em lote
- Novo endpoint `POST /api/social/ad/batch/generate` (fire-and-forget) gera anúncios para N produtos e agenda automaticamente nos picos 12h/18h/21h ao longo de N dias
- `GET /api/social/ad/batch/status` retorna progresso em tempo real (total / gerados / agendados / falhas)
- Limite de segurança: 30 produtos por lote (proteção contra estouro do orçamento da Universal Key)
- UI: botão "Modo Lote" no Criar Anúncio → checkboxes nos product cards → "Gerar e Agendar N" → barra de progresso

### 3. Dashboard de progresso do enriquecimento ⭐
- Novo módulo `enrichment_tracker.py` mantém em memória o estágio de cada SKU
- Estágios: queued → waiting_sync → enriching → done/failed
- Integrado em `bling_enrichment.enrich_product_by_sku` — track automático em cada transição
- Endpoint `GET /api/enrich/progress` + `DELETE /api/enrich/progress` (limpa histórico)
- Nova página `/progresso` com:
  - 4 cards de resumo (total / ativos / concluídos / falhas)
  - Tabela com SKU, produto, estágio (chip colorido), detalhe (estoque+imgs em real-time), timestamp
  - Auto-refresh a cada 3 segundos (toggle on/off)
  - Botão "Limpar histórico"

### YouTube Shorts (P2-d — não implementado)
- Adiado para próxima sprint. Complexidade: OAuth 2.0 Google + ffmpeg para geração de vídeo 9:16 + TTS de áudio + resumable upload
- Quota crítica: `videos.insert` = 100/dia por projeto Google Cloud

- Nova página `/setup-redes` com checklist visual + guia passo-a-passo
- Backend: `GET /api/social/onboarding/status` agrega o estado de cada integração:
  - Meta: credenciais salvas / token válido / página selecionada / Instagram vinculado
  - Pinterest: token funcional (detecta Sandbox) / board padrão
- UI mostra:
  - Barra de progresso geral (X/6 prontos)
  - Cartão "Próxima ação" destacando o próximo passo (com botão direto)
  - Status colorido de cada item (verde/amarelo/vermelho/cinza)
  - Guias expandíveis com instruções completas (Meta + Pinterest)
  - Banner "Pronto para publicar!" quando token + página estão OK
  - Links externos diretos: business.facebook.com (Instagram), developers.pinterest.com (Production)
- Detecta token expirado e exibe mensagem específica
- Detecta app Pinterest em Sandbox e orienta como aplicar para Produção


- Restaurado o trigger automático de enriquecimento após cadastro JohnDrop
- **Novo**: função `_wait_for_johndrop_sync(product_id, sku)` em `bling_enrichment.py` que aguarda o sync JohnDrop→Bling completar antes de prosseguir com a conversão formato=V
- Critério de "sync completo": estoque saldoVirtualTotal > 0 **OU** ao menos 1 imagem em midia.imagens — qualquer dos dois sinaliza que o JohnDrop terminou de empurrar o produto
- Polling: 12 tentativas × 15s = até **3 minutos** de espera, retornando imediatamente assim que detecta o sync
- Reutiliza imagens da Bling (em vez das URLs S3 presigned do JohnDrop) quando disponíveis — URLs Bling são mais estáveis
- **4 testes unitários** em `test_wait_sync.py` validam: stock pronto, imagens prontas, polling até chegar, timeout gracioso
- Resultado esperado: variações criadas com estoque correto distribuído + imagens em cada variação filha, automaticamente, sem intervenção manual

### Robô separado do enriquecimento — REVERTIDO
- O usuário decidiu manter o trigger automático, mas com a espera inteligente acima

### Seleção de Página Meta (P0)
- Novo endpoint `GET /api/social/meta/pages` lista todas as páginas que o token tem acesso, com Instagram linkado
- Novo endpoint `POST /api/social/meta/select-page` para escolher página + auto-detectar IG vinculado
- Novo botão "Escolher Página" (azul) na UI Redes Sociais
- **Page ID corrigido** de `37252617084329081` (TotyShop antigo) para `6937722930491369` (TotyShop.com, a página correta com Instagram vinculado)

### Melhorias de UX nos erros
- Pinterest "consumer type not supported" agora exibe explicação completa com passos para "Apply for Production" no dev console
- Status Meta na UI mostra mensagem amarela explicativa quando Instagram Business não está vinculado, com link para business.facebook.com
- Botão "Escolher Página" mostra estado claro: token expirado, IG por página, página atualmente selecionada
## Atualizações 06/02/2026 (continuação)
### Otimização /ad/products (P2-a)
- Nova coleção MongoDB `bling_enriched_cache` populada automaticamente após enriquecimento
- `/ad/products` agora retorna em ~13ms (antes ~30s para 30 produtos — **2300× mais rápido**)
- Endpoint POST `/ad/products/backfill` (fire-and-forget) para popular cache de produtos já enriquecidos
- GET `/ad/products/backfill-status` para monitorar progresso

### Agendador de Anúncios (P2-b)
- Worker assíncrono em `social_scheduler.py` roda a cada 60s
- Horários de pico padrão (Brasil): 12h, 18h, 21h
- Endpoints:
  - `POST /ad/schedule` — agenda 1 anúncio para próximo pico (ou ISO específico)
  - `POST /ad/schedule/bulk` — agenda vários distribuídos pelos picos
  - `GET /ad/schedule` — lista agendamentos (filtros: pending/published/failed/cancelled)
  - `DELETE /ad/schedule/{id}` — cancela
  - `GET /ad/scheduler/status` — estado do worker
- Frontend: nova página `/agenda` com tabela, filtros por status, cancelamento
- Botão "Agendar para próximo pico" no Criar Anúncio
- Retry automático até 3 tentativas em caso de falha

### Pinterest (P2-c)
- Serviço `pinterest_service.py` com endpoints:
  - `POST /social/pinterest/credentials` — salva access token criptografado
  - `POST /social/pinterest/test` — valida token + retorna username
  - `GET /social/pinterest/boards` — lista boards do usuário
  - `POST /social/pinterest/pin` — cria pin (image_url + title + description + board_id)
- UI integrada na página Redes Sociais (seção Pinterest abaixo de Meta)
- Checkbox Pinterest no Criar Anúncio (multi-channel select)
- `/ad/publish` agora aceita `publish_pinterest=true` + `pinterest_board_id`

## YouTube Shorts (próxima sprint — P2-d)
- Mais complexo: requer OAuth 2.0 Google + refresh tokens + resumable upload + geração de vídeo (9:16)
- Stack proposta: imagem 1080×1920 (Nano Banana) + áudio TTS Claude/OpenAI + ffmpeg merge
- Quota crítica: `videos.insert` = 100/dia por projeto Google Cloud

## Backlog (P1/P2)

## Atualizações 22/02/2026

### Correção: imagens nas variações + Backfill via CSV ⭐
- **Bug**: `_copy_images_to_children` em `bling_variations.py` tinha sido convertida em no-op por um agente anterior assumindo que "Bling silenciosamente ignora PATCH em variações". **Errado**. Restaurei o PATCH com `imagensURL` e validei: Bling aceita perfeitamente quando as URLs são as internas do próprio Bling (testado em KA-9103: 3/3 variações com 6 imagens cada após refetch do pai).
- Agora produtos NOVOS cadastrados com variações terão imagens replicadas em todos os children automaticamente.
- **Backfill por CSV**: script `/tmp/backfill_csv_imgs.py` que lê o CSV exportado do Bling, extrai o `Jonhdrop id` da coluna Observações, abre a página JonhDrop de cada produto, extrai as URLs das imagens originais e faz PATCH no Bling (com retry e limite de 4 imagens por chamada para evitar 504 do Cloudflare). Resultado em 39 produtos: 20 pais + 10 variações corrigidos, 17 já OK, 0 erros, 7m27s.

### Sincronização de Estoque JohnDrop → Bling (NOVO MÓDULO ISOLADO)
- Módulo `stock_sync.py` + scraper `stock_sync_bot.py` + página `/estoque-sync`.
- Endpoints: `POST /api/stock-sync/run`, `GET /api/stock-sync/status`.
- Fluxo: login JonhDrop → varre "Meus Produtos" (100/pág, paginado) + "Ver todos Alertas" → atualiza Bling. Para variações: respeita "esgotado"/quantidade específica na descrição; restante divide igualmente. Preço também atualizado via PATCH.
- Bugs corrigidos durante validação:
  1. SKU parseado errado ("GDR1015 Catálogo: GDR1015") — split por "Catálogo:" literal
  2. Page-size 100/pág não aplicado — JS evaluate force change event
  3. Sino → "Ver todos Alertas" não clicado — JS evaluate com `closest('a, button')`
- 8 testes unitários cobrindo distribuição (par, ímpar, esgotado, explícito, mix, zero, excedente, única).
- Sync de teste: 499 SKUs catalogados em 1m20s, 38/39 atualizações na fase inicial (97% sucesso).

### Correção: worker liberava enriquecimento sem imagens (revertido)
- Bug introduzido nesta sessão e revertido na mesma: o gate voltou a ser **APENAS imagens** (a "bagagem" pousou).
- Removido `FORCE_AFTER_ATTEMPTS`, `MAX_ATTEMPTS=80` (~2h paciência).
- 4 testes de regressão.

### Correção: parser de variações descartava cores compostas
- "Cinza com preto" (3 palavras) era filtrada → resultado colapsava para `[]` (single item rule).
- Limite subido para 3 palavras, mantendo filtros descritivos.
- 5 testes de regressão.

### Aba "Últimos 50 SKUs" no Enriquecimento em Lote
- Endpoint `GET /api/bling/recent-skus?limit=50` agrega de `enrich_pending` + `product_raw` + `bling_enriched_cache`. Latência <5s.
- UI `/bling-lote`: aba padrão "Últimos 50" com badges, banner de erro, checkbox desabilitado para itens sem product_id.
- Endpoint utilitário `DELETE /api/bling/raw-description/{sku}`.

### Diagnóstico de imagens faltantes (causa raiz)
- Storage do plano Bling tinha estourado — todos os produtos novos chegavam sem imagem.
- Hipótese do usuário confirmada via varredura de 100 produtos: 0% com imagem na página 1 vs 100% na página 4. Usuário liberou espaço — problema resolvido.

### Status final do projeto
- ✅ Robô JohnDrop cadastra produtos (cadastro + variações + códigos)
- ✅ Worker delayed aguarda imagens chegarem do sync nativo JohnDrop
- ✅ Enriquecimento completo: descrição + 8 bullets + marca "Generico" + condição "Novo" + produção "Terceiros" + fornecedor JONH VARIEDADES
- ✅ Variações com códigos `<sku>-<sigla>` (AZ, VD, PT) e estoque balanceado
- ✅ Imagens replicadas em todas as variações
- ✅ Sync Estoque diário JohnDrop→Bling
- ✅ Módulo Social: Meta (FB/IG), Pinterest, YouTube Shorts (setup wizard + scheduler)
- ✅ Onboarding/Setup wizard de redes sociais

### Backlog ativo

### Sincronização de Estoque JohnDrop → Bling ⭐ (NOVO MÓDULO ISOLADO)
- Novo módulo `stock_sync.py` + scraper `stock_sync_bot.py` totalmente isolados (NÃO tocam o fluxo de cadastro existente).
- Endpoints: `POST /api/stock-sync/run`, `GET /api/stock-sync/status`.
- Página `/estoque-sync` com botão manual + tabela de resultados (atualizados / sem Bling / erros).
- Fluxo:
  1. Scraper faz login na JohnDrop, varre **Meus Produtos** (paginado, escolhe 100/página) → SKU + estoque + preço.
  2. Abre **Alertas** via URL direta ou clicando no sino → "Ver todos Alertas". Capta alertas de "Preço atualizado" (extrai novo preço via regex `R$ X para R$ Y`).
  3. Merge: alertas têm precedência sobre catálogo quando há sobreposição.
  4. Para cada SKU:
     - Busca produto no Bling pelo código exato. Se não existir → ignora (per regra do usuário).
     - **Variações**: lê `product_raw.raw_description`, identifica nomes via `_parse_variations` e quantidades específicas via `_parse_variation_quantities` (suporta "esgotado", "Cor: 5", "(5 un)" etc.). Cores esgotadas recebem 0; com número específico recebem aquele valor; o restante divide o estoque remanescente.
     - **Simples**: POST /estoques (operacao=B Balanço).
     - **Preço**: PATCH /produtos/{id} se diferente do atual.
- Persistência em `stock_sync_runs` com run_id + reports detalhados.
- 8 testes unitários em `/app/backend/tests/test_stock_sync.py` validando distribuição (par/ímpar, esgotado, explícito, mix, zero, excedente, única).

### Bug fix: Worker liberava enriquecimento sem imagens
- Bug introduzido nesta sessão e revertido: o gate voltou a ser **APENAS imagens** (a "bagagem" pousou).
- Removido `FORCE_AFTER_ATTEMPTS`, `MAX_ATTEMPTS` aumentado para 80 (~2h paciência).
- 4 testes de regressão em `/app/backend/tests/test_worker_gate_and_parser.py`.

### Bug fix: Parser de variações descartava cores compostas
- "Cinza com preto" e "Vermelho com preto" (3 palavras) eram filtradas, fazendo o resultado colapsar para `[]`.
- Subido limite para 3 palavras, mantendo filtros de frases descritivas.
- 5 testes de regressão cobrindo cores simples, compostas, disclaimer, e filtros descritivos.

### Aba "Últimos 50 SKUs" no Enriquecimento em Lote
- Endpoint `GET /api/bling/recent-skus?limit=50` agrega de `enrich_pending` + `product_raw` + `bling_enriched_cache`. Latência <5s.
- UI `/bling-lote`: aba padrão "Últimos 50" com badges Enriquecido/Pendente/Aguardando Bling, banner de erro, checkbox desabilitado para itens sem product_id.
- Endpoint utilitário `DELETE /api/bling/raw-description/{sku}` para limpar dados de teste.

### Bling Storage detectado cheio (root cause de imagens não aparecerem)
- Investigação revelou que produtos pós-determinada data ficavam sem imagens no Bling.
- Causa: storage do plano Bling cheio. Usuário liberou espaço — problema resolvido.

### Backlog ativo
- **P1**: Usuário renovar Long-Lived Page Access Token Meta usando botão "Tornar Token Vitalício"
- **P1**: Usuário configurar `instagram_business_id` (linkar Instagram Business à Página)
- **P1**: Opção "Limpar e re-enriquecer" (inativar variações erradas no Bling)
- **P2**: Reconciler de background para preencher `product_id` em `enrich_pending` (substitui o fallback de 10 chamadas inline)
- **P2**: Botão "Materializar imagens no Bling" (UI guide para o toggle manual)
- **P2**: Conta JohnDrop com mensalidade atrasada (depende do user)
- **P2**: Migrar `@app.on_event` → FastAPI lifespan
- **P2**: Limpeza de warnings de hooks React em Robot.js / Settings.js

## [2026-02] Auto-Sync de Novas Categorias Multiloja (P0)

**Solicitação do usuário:** "sempre que eu cadastrar uma nova categoria o robô vai fazer o processo automático para as plataformas"

**Decisão do usuário:**
- Trigger: manual via botão na UI ("Sincronizar Novas")
- Comportamento: aplicar automaticamente nos marketplaces sem revisão manual

### Backend
- `category_mapping.get_new_bling_categories()` — lista categorias Bling que não têm preview.
- `category_mapping.map_single_category()` — LLM matching de UMA categoria contra todos os marketplaces, idempotente, com `auto_approve=True`, flag `applied=False`.
- `category_mapping.sync_new_categories()` — orquestrador: detecta novas → usa árvores em cache (roda scan se vazio) → LLM → chama Playwright para aplicar.
- `category_mapping_bot.apply_mappings_for_categories()` — Playwright: para cada categoria, marca checkbox pela descrição, abre modal "Vincular categorias multiloja", para cada preview approved seleciona marketplace + categoria + clica Adicionar/Salvar, marca `applied=True` no Mongo.
- Endpoints:
  - `GET /api/category-mapping/new-count` → `{pending: N}` categorias pendentes.
  - `POST /api/category-mapping/sync-new` → dispara pipeline em background.
  - `GET /api/category-mapping/sync-new/status` → fase atual + last_summary.

### Frontend (`/categorias-multiloja`)
- Botão verde **"Sincronizar Novas"** com badge da contagem pendente (128 detectadas na 1ª execução).
- Botão laranja **"Rescan completo"** renomeado para deixar claro que é reescanear árvores.
- Banner de progresso mostra a fase atual (`detect` → `scanning_trees` → `matching` → `applying`).
- Card de resumo pós-execução: novas / pares gerados / vínculos aplicados.

### Testes
- `tests/test_category_mapping_autosync.py`: 5 testes cobrindo score de tokens, filtro de categorias novas, idempotência por (bling_id, marketplace), auto-aprovação e caso de "sem sugestão LLM". Todos verdes.

### Backlog atualizado
- **P2**: Recolher credenciais Bling salvas em vez de pedir toda vez (armazenar cifrado com opt-in).
- **P2**: Toggle "aplicar automaticamente" (usuário pediu ON por default; deixar configurável).
- **P2**: Filtro de confiança mínima antes de aplicar (ex: só ≥0.6 vai pro Playwright).
- **P2**: Progresso em tempo real via WebSocket para o Stock Sync e Category Auto-Sync.
- **P2**: Refatoração de `server.py` (642 linhas) → dividir em `/app/backend/routes/`.


## [2026-09-02] Fornecedor JONH + Multiloja automáticos no enriquecimento (P0) ✅
Pedido do usuário: ao enriquecer (individual e em lote), gravar o **ID do produto na JohnDrop
("Meus Produtos" → coluna Id)** na aba Fornecedor (JONH VARIEDADES) e vincular o produto às lojas
**Loja Virtual, Amazon, Kwai e Shopee** com "ID do Fornecedor" = ID JohnDrop e **todas** as
categorias da loja marcadas (confirmado pelo usuário: lista completa da loja).

### Descobertas técnicas
- Interface web do Bling é bloqueada por Cloudflare (403) para Playwright → tudo via API v3.
- `POST/PUT /produtos/lojas`: `fornecedorLoja.id` = "ID do fornecedor na loja virtual" (inteiro livre →
  ID JohnDrop); `categoriasProdutos[].id` aceita **ids de `/categorias/lojas`** (ids de categoria de
  produto são silenciosamente descartados).
- Lojas ativas via `GET /canais-venda` (`situacao==1`), tipos `BlingLojaVirtual`, `Amazon`, `Kwai`, `Shopee`.
- `POST /produtos/fornecedores` já existia mas não gravava o código quando `johndrop_id` era desconhecido.

### Backend
- `johndrop_products.py` (novo): scraper de "Meus Produtos" (reusa `stock_sync_bot._scrape_catalog`, agora
  com `johndrop_id` + `name`) → Mongo `johndrop_products` {sku, johndrop_id}; `resolve_johndrop_id()` faz
  refresh automático se cache > 6h. Sync de estoque também alimenta o cache.
- `bling_multistore.py` (novo): `ensure_supplier()` (cria/atualiza codigo), `ensure_store_links()`
  (cria/atualiza vínculo por loja, preserva preço existente), `apply()` — idempotente (2ª execução = "ok").
- `bling_enrichment.apply_supplier_and_stores()` chamado ao final de `enrich_product_by_sku` (inclusive no
  caminho parcial quando a IA falha). Resultado inclui `johndrop_id`, `supplier`, `stores`.
- `bulk_enrichment`: `mode="supplier_stores"` (sem IA) e `collect_all_ids()`; job faz refresh dos IDs se stale.
- Endpoints: `POST /api/bling/enrich-bulk {mode, all_products}`, `GET/POST /api/johndrop/products/{status,refresh,lookup}`,
  `POST /api/bling/multistore/apply`, `GET /api/bling/multistore/status/{id}`.

### Frontend (`/bling-lote`)
- Card "IDs JohnDrop" (total, última atualização, botão Atualizar IDs).
- Botões "Fornecedor + Multiloja (selecionados)" e "… em todos" (modal com limite).
- Job card mostra modo e últimas mensagens por SKU.

### Testes
- `test_reports/iteration_8.json`: 11/11 backend + UI OK. Idempotência confirmada em KA-192-5G (ID 139252).
- Produtos já processados: KA-192-5G, AL-B1323, EL-2727. Cache com 999 SKUs JohnDrop.

### Backlog
- P1 Variações Mini Fan URSO (20220A, 7 cores, 200 un) e AL-T12 (remover "Esgotado").
- P1 Re-enriquecimento LLM de 16 SKUs (aguarda saldo da Universal Key).
- P2 Mapeamento multiloja de categorias (somente via API; Playwright no Bling está bloqueado por Cloudflare).
- Rodar "Fornecedor + Multiloja em todos" para preencher produtos antigos (aguarda ok do usuário).

### [2026-09-02] Correção: produtos novos ficavam sem ID JohnDrop
- Causa: cache de IDs só era relido após 6h; produtos recém-cadastrados não estavam nele.
- Fix (`johndrop_products.py`): SKU ausente dispara releitura de "Meus Produtos" (máx. 1x/10 min);
  SKUs ainda sem ID vão para `multistore_pending` e são completados automaticamente após o próximo
  refresh (`_retry_pending`). Status expõe `pending_without_id` (mostrado na UI).
- Timing esperado: worker enriquece ~1–3 min após o produto ficar completo no Bling (poll 90s) e já
  aplica fornecedor + multiloja na sequência.
- Job "Fornecedor + Multiloja em todos" (952 produtos) relançado às 05:40 UTC (~1–2h). Atenção: hot
  reload do backend mata o job em memória — não editar backend enquanto roda.
- SKUs sem correspondência em "Meus Produtos" (ex.: CBO-7136, KA-151, AN-S10, AL-1411) ficam pendentes.

### [2026-09-02] Ajustes pedidos pelo usuário (multiloja + variações esgotadas)
- **"ID na loja" NÃO deve ser preenchido** (só ID do fornecedor + categorias). Bling exige `codigo`;
  enviar `" "` grava vazio. Valor atual == SKU (gravado antes) ou vazio → limpa; outro valor → preservado.
  Lote "em todos" relançado para limpar os já processados.
- **Variação esgotada**: nunca remover; fica com 0 e o saldo vai para as demais disponíveis
  (`bling_variations.rebalance_children_stock`, chamado quando o pai já tem variações). Nome literal
  "Esgotado"/"Indisponível" também é tratado como 0.
- AL-T12: agora Preto=200, Rosa/Verde/Ciano/Azul/Branco/"Esgotado"=0 (variação "Esgotado" mantida).
- Mini Fan URSO 20220A: 7 cores criadas (RSC, RSE, P, AZC, AZE, BR, MR), 200 un distribuídos (28–29 cada).
- Siglas compostas ("Rosa Claro"→RSC) + dedupe de código filho; timeout de escrita Bling → 90s
  (PATCH de variações passava de 20s e gerava "erro de rede" falso).
- Pais já em formato V não esperam 60s pelo estoque (rebalance cuida).

### [2026-09-02] Bug fix: sync de estoque ignorava `Cor:Preto` e dividia AL-T12 errado
- **Causa raiz**: `stock_sync._apply_to_variations()` tentava casar as cores do `product_raw`
  apenas pelo sufixo do nome completo do filho. Em produtos como `AL-T12`, o Bling expõe a opção
  também em `variacao.nome="Cor:Preto"`; como esse campo não era usado, o parser não encontrava
  "Preto/Rosa/..." e caía no fallback de dividir o estoque entre todas as variações.
- **Correção**: novo helper `_child_variation_keys()` em `stock_sync.py` normaliza tanto
  `variacao.nome` quanto o nome do produto filho, aceitando chaves como `Cor:Preto` e `Preto`.
- **Regressão coberta**: `test_child_variation_keys_extracts_option_from_variacao_nome_and_product_name`
  adicionado em `backend/tests/test_stock_sync.py`.
- **Validação agent-tested**:
  - `pytest /app/backend/tests/test_stock_sync.py -q` → **9 passed**.
  - Fix aplicado ao SKU `AL-T12` em produção Bling: **Preto=200** e
    **Rosa/Verde/Ciano/Azul/Branco=0**.

### [2026-09-06] Revisão do fluxo manual, lote antigo→novo e feedback do Sync Estoque
- **Problema reportado pelo usuário**:
  1. enriquecimento manual parecia não completar todas as tarefas do projeto;
  2. o botão **Iniciar** do modal de lote parecia não funcionar;
  3. o lote precisava priorizar os produtos **mais antigos primeiro**;
  4. o Sync de Estoque não mostrava claramente o que estava fazendo.

#### Backend
- `bling_enrichment.py`
  - novo `_core_patch_already_applied()` evita PATCH redundante quando o produto já está com os campos centrais corretos;
  - fallback resiliente: mesmo se o PATCH do Bling voltar 502/503/504, o código revalida o estado real do produto antes de marcar erro;
  - reexecução manual agora continua completando **variações + fornecedor + multiloja** mesmo em produtos já enriquecidos anteriormente;
  - logs de sucesso passaram a registrar também `supplier` e `stores`.
- `bulk_enrichment.py`
  - conceito de produto "pendente" passou a considerar o projeto completo: **conteúdo + ID JohnDrop + fornecedor + multiloja**;
  - listagem principal agora trabalha com **pais/simples** e ordena **do mais antigo para o mais novo** via ordenação por `id` crescente;
  - `pending_reason` expõe a causa pendente (ex.: `id_johndrop, fornecedor_multiloja`);
  - o botão de lote deixou de fazer a varredura síncrona no request HTTP: agora inicia um **job em background** com `phase=collecting`, retornando imediatamente ao frontend;
  - `_fetch_full()` e a varredura do catálogo ficaram tolerantes a falhas temporárias do Bling.
- `bling_multistore.py`
  - novo `get_product_status()` centraliza o status real de fornecedor/lojas;
  - novo `is_status_complete()` para avaliar se as 4 lojas-alvo estão realmente completas.
- `stock_sync.py` + `server.py`
  - `stock-sync/status` agora marca runs antigos presos como `interrupted`;
  - persistência de progresso real no Mongo: `processed` e `current_sku`.
- `stock_sync_bot.py`
  - usa `_ensure_chromium_installed()` e `executable_path` explícito para reduzir falhas do Playwright no Sync de Estoque.

#### Frontend
- `/bling-lote`
  - texto da tela e botão principal deixam explícito: **pendentes antigos → novos**;
  - tabela passou a mostrar coluna **Pendência**;
  - card do job mostra fase `coletando` e observação do passo atual;
  - clique em **Iniciar** agora fecha o modal e o job aparece imediatamente em background.
- `/bling`
  - histórico expandido mostra também **ID JohnDrop**, **Fornecedor** e status por **Loja**.
- `/estoque-sync`
  - banner e rodapé mostram progresso real, SKU atual e totais alterados;
  - distribuição de variações aparece mais legível na tabela.

#### Validação agent-tested
- `pytest /app/backend/tests/test_multistore_johndrop.py /app/backend/tests/test_stock_sync.py -q` → **20 passed**.
- Reexecução manual validada por API:
  - `J-91PRO` → `ok:true`, `johndrop_id=178163`, fornecedor + 4 lojas completas.
  - `AL-T12` → `ok:true`, `johndrop_id=139314`, fornecedor + 4 lojas completas.
- `GET /api/bling/multistore/status/{id}` validou Amazon/Shopee/Kwai/Loja Virtual com `fornecedor_loja_id` correto e categorias > 0 para ambos os SKUs.
- Frontend retestado com agente UI: botão **Iniciar** do modal de lote **funcionando**, fechando modal e iniciando o job com `phase=collecting`.

### [2026-09-06/07] Shopee Guard — integração Shopee Open Platform + Bling (agent-tested, sem conexão real ainda)
- **Objetivo**: sincronizar categorias oficiais Shopee → vínculos `/categorias/lojas` da loja Shopee no Bling; validar
  produtos (categoria folha, imagens, preço, estoque, peso/dimensões, atributos obrigatórios da categoria, palavras
  proibidas) e **bloquear** reprovados removendo o vínculo `/produtos/lojas` da loja Shopee (só a Shopee; outros canais intactos).
- **Backend** `backend/shopee_guard.py` (router `/api/shopee/*`): `credentials` (Partner ID numérico + Partner Key Fernet),
  `authorize-url` (`/api/v2/shop/auth_partner` assinado HMAC), `callback` (troca code→token, refresh automático),
  `categories/sync` (+status), `categories/search`, `mappings`, `mappings/manual`, `validation/run` (+status, `apply_to_bling=false`
  = prévia sem tocar no Bling), `validation/products`, `validation/product/{id}`. Host configurável via `SHOPEE_API_BASE_URL`
  (default produção BR `https://openplatform.shopee.com.br`; sandbox exige outro host).
- **Guardião automático** em `bling_multistore.ensure_store_links`: só atua quando Shopee conectada **e** categorias já
  sincronizadas; caso contrário retorna APPROVED (sem regressão: `test_multistore_johndrop.py` 11/11).
- Mapeamento automático só aplica com confiança ≥0.58 (praticamente nome exato); demais ficam em `review` com seletor
  manual de categoria folha na UI (`ShopeeMappingPicker`). Mapeamento `manual` é preservado em re-sync.
- Palavras proibidas usam regex com fronteira de palavra (ex.: "Armário" não bloqueia).
- **Frontend** `/shopee-export` (`ShopeeExportGuard.js`), item "Shopee Guard" na sidebar e card em Configurações.
- Coleções Mongo: `integration_credentials`(provider=shopee), `shopee_categories`, `shopee_attribute_rules`,
  `shopee_category_mappings`, `shopee_validation_reports`, `shopee_category_sync_runs`, `shopee_validation_runs`.
- Testes: `tests/test_shopee_guard.py` 7 passed; `tests/test_shopee_guard_api.py` (testing agent, iteration_9) 10/10; UI OK.
- Corrigido pós-teste: status endpoints serializavam `asyncio.Task` (500) e partner_id não numérico (500 → 400).
- **Pendente (usuário)**: salvar Partner ID/Key na tela, registrar o Redirect URL no console Shopee e clicar "Conectar Shopee";
  depois rodar "Sincronizar categorias" e "Só analisar (prévia)" antes de "Validar e bloquear".
- Aviso: hot reload do backend derruba jobs em memória; uma vez o worker uvicorn ficou travado (porta com backlog) e precisou de
  `supervisorctl restart backend`.

### [2026-09-07] Usuário desistiu da parte Shopee
- Pedido: "esquecer" a integração Shopee e manter o restante funcionando. Removidos o item "Shopee Guard" da sidebar e o card
  em Configurações. Código backend/rota `/shopee-export` permanecem inertes (guardião só age com Shopee conectada — está
  desconectada). Verificado: `multistore/apply` KA-192-5G → Amazon/Shopee/Kwai/Loja Virtual "ok"; Bling conectado.
- NÃO retomar Shopee sem o usuário pedir explicitamente.

### [2026-09-07] Lote resumível + ordem novo→antigo + IA só quando falta + Sync Estoque claro (agent-tested, iteration_10 100%)
- **Retomar lote após reinício**: `bulk_enrichment` espelha o job em Mongo `bulk_jobs` (product_ids, completed, items…);
  `server._startup` chama `bulk_enrichment.resume_interrupted()` que continua do índice `completed`. Verificado com
  `supervisorctl restart backend` no meio de um lote (3/3 concluído, `resumed:true`, nota "retomado após reinício").
- **Causa raiz do "servidor travado" após hot reload**: processo antigo do uvicorn ficava vivo esperando filho Playwright
  (node driver) → o novo processo nunca subia (porta 8001 com backlog, curl 000). Fix: `@app.on_event("shutdown")` agenda
  `os._exit(0)` em 5s. Se acontecer de novo: `kill -9` do `spawn_main` antigo + `supervisorctl restart backend`.
- **Ordem do lote**: `order` (`asc`|`desc`) em `POST /bling/enrich-bulk` (ids, not_enriched, all_products); UI `OrderPicker`
  nos dois modais de "/bling-lote"; card do job mostra "antigo → novo"/"novo → antigo" e "retomado".
- **Enriquecimento completo sem gastar IA**: modo `full` no lote usa `bling_enrichment.complete_existing_product()` quando o
  produto já tem descricaoCurta+descricaoComplementar (metadados + variações + fornecedor + 4 lojas, sem LLM). Mensagem
  "completado sem IA". Escolha explícita do usuário.
- **Sync Estoque**: fases (`login`→`catalogo`→`alertas`→`aplicando_bling`, `phase_label` em pt) gravadas em `stock_sync_runs`
  via `start_run/set_phase/fail_run`; `stock_sync_bot.collect_supplier_items(on_phase=...)`; por SKU `summary` legível
  ("Estoque 12 → 20 (Preto 10, Rosa 10) · Preço R$ 9,90 → R$ 12,00" / "Estoque já estava em 20"); não grava no Bling quando
  igual (`stock_unchanged`, contador `unchanged`); variações só gravam filhos cujo saldo mudou e pai só zera se algo mudou.
  UI: banner com passos, card "Já estavam iguais", filtro "Já iguais", coluna "O que foi feito no Bling".
- Preview hiberna ~15 min sem uso (plataforma). Para 24/7: Deploy (50 créditos/mês). Usuário não entendeu a pergunta sobre
  isso — explicar de forma simples quando perguntar.

### [2026-09-07] Central de Atividade: Painel "Acontecendo agora", Avisos, Sync agendado (agent-tested, iteration_11 100%)
- `backend/activity_center.py`: `GET /activity/overview` (lote, sync estoque + agendamento, worker automático, IDs JohnDrop,
  avisos não lidos, últimos 12 logs); `notifications` Mongo (`notify()`), `GET /activity/notifications`, `POST .../{id}/read`,
  `POST .../read-all`; `GET/PUT /stock-sync/schedule` (settings key `stock_sync_schedule`, tz America/Sao_Paulo) e loop
  de 30s que dispara `server._start_stock_sync()` no horário (1x/dia, `last_auto_run_date`).
- Aviso de término: `bulk_enrichment.job.missing_ids` (SKUs sem ID JohnDrop) + `_notify_finished()` → aviso `bulk_done` com
  contagem e lista; Sync de Estoque gera `stock_sync_done`/`stock_sync_error`.
- Frontend: Dashboard com `ActivityNow` (3 cards vivos), `NoticeList` (dismiss, lista de SKUs sem ID expansível),
  `RecentLogs`; badge de não lidos no item "Painel" (Layout); `StockSyncSchedule` em /estoque-sync (explica que o sync lê
  TODOS os produtos da JohnDrop e só grava no Bling o que mudou). Horários exibidos no fuso de Brasília.
- Agendamento está DESLIGADO por padrão; usuário decide o horário.

### [2026-09-07] Bug fix: TZ-002 quantidades por cor com zero à esquerda (agent-tested, iteration_12 100%)
- **Problema reportado pelo usuário**: ao enriquecer o SKU `TZ-002`, a descrição JohnDrop tinha cores com quantidades como
  `Roxo (08 und)`, `Pink (03 und)`, `Azul (02 und)`, mas o robô interpretava estoque `0` para todas as variações.
- **Causa raiz**: `_parse_variation_quantities()` tratava qualquer `0` após o nome da cor como "sem estoque", inclusive o
  primeiro dígito de números com zero à esquerda (`08`, `03`, `02`).
- **Correção**: o padrão de estoque zero agora exige zero isolado (`0(?!\d)`) e o parser aceita unidades `und`, `unid`,
  `unidade(s)`, `pcs`, `peça(s)`.
- **Resultado esperado para TZ-002**: `Roxo=8`, `Pink=3`, `Azul=2`, `Branco=8`, `Ciano=8`, `Cinza=2`, `Amarelo=0`, `Preto=0`.
- **Validação**: `pytest /app/backend/tests/test_worker_gate_and_parser.py /app/backend/tests/test_stock_sync.py -q` →
  **33 passed**; testing agent iteration_12 backend-only → **100%**.

### [2026-10-07] Planilhas oficiais Marketplace: Magalu, Shopee e Amazon (agent-tested, iteration_13 100%)
- **Pedido do usuário**: preencher ao máximo as planilhas oficiais de cadastro da Magazine Luiza, Shopee e Amazon consultando
  Bling + JohnDrop, usando IA quando necessário e começando com poucos SKUs para validação.
- **Templates oficiais salvos**:
  - `/app/backend/templates/magalu_template.xlsx`
  - `/app/backend/templates/shopee_template.xlsx`
  - `/app/backend/templates/amazon_template.xlsm`
- **Backend**: novo módulo `/app/backend/magalu_export.py` com endpoints `POST /api/magalu/preview` e `POST /api/magalu/export`.
  O payload aceita `marketplace: magalu|shopee|amazon`, `skus`, `limit`, `use_ai`, `include_variations`.
- **Preenchimento máximo implementado**:
  - Magalu: abas `PRODUTO`, `ESTOQUE`, `PREÇO`; título, descrição, marca, EAN, NCM quando existir, origem, peso, medidas,
    tipo de produto, imagens, ficha técnica, variações, preço e estoque.
  - Shopee: aba `Modelo` preservada via edição XML direta porque o XLSX enviado não abre corretamente com openpyxl; preenche
    título, descrição, SKU principal/variação, variação, imagem por variação, preço, estoque, GTIN, imagens, peso, medidas,
    logística e campos fiscais conservadores quando seguro. Categoria oficial Shopee fica marcada para revisão quando não há ID.
  - Amazon: preserva `.xlsm` com `keep_vba=True`; preenche aba `Modelo` a partir da linha 7 com SKU, ação, EAN, peso,
    condição, imagens, NCM, origem, estoque, preço, envio, dimensões, bateria/não perigoso quando seguro.
- **Fallback**: se Bling não responder, o gerador usa `product_raw` JohnDrop + `bling_enriched_cache` para não travar a planilha.
- **TZ-002 validado**: exporta 8 linhas/variações com estoques `RX=8`, `PK=3`, `AZ=2`, `BR=8`, `CI=8`, `CZ=2`, `AM=0`, `PT=0`.
- **Frontend**: página `/magalu` virou “Planilhas Marketplace”, com seletor Magalu/Shopee/Amazon, SKUs, IA, variações, prévia,
  avisos de revisão e download.
- **Validação**: `pytest /app/backend/tests/test_marketplace_exports.py /app/backend/tests/test_marketplace_exports_api.py -q`
  → **7 passed**; build frontend passou; testing agent iteration_13 backend+frontend → **100%**, sem mocks.
- **Limite importante**: não há integração OAuth/API com Seller Shopee/Amazon/Magalu; o robô gera as planilhas oficiais para upload.
  Campos que exigem taxonomia/categoria oficial do seller ou decisão contábil são preenchidos apenas quando seguro ou sinalizados
  para revisão.

### [2026-10-29] Robô Dropper separado + variações por política de escolha/imagem/marca (agent-tested/self-tested)
- **Pedido do usuário**: manter o robô JohnDrop sem mudanças e criar um robô Dropper que faça o mesmo fluxo operacional com o
  novo fornecedor, começando com 5 produtos, criando/localizando fornecedor Dropper no Bling e usando marca/IA/imagens quando
  possível. Usuário autorizou uso do login Dropper via robô navegador.
- **Credenciais**: `DROPPER_USERNAME` e `DROPPER_PASSWORD` foram salvos via ferramenta segura de secrets; nunca expor valores.
- **Backend criado**: `/app/backend/dropper_bot.py`, rotas:
  - `GET /api/dropper/status`
  - `POST /api/dropper/login-test`
  - `POST /api/dropper/scrape/start`
  - `GET /api/dropper/products`
  - `POST /api/dropper/import/start`
  - `POST /api/dropper/supplier/ensure`
  - `POST /api/dropper/stop`
  - `GET /api/dropper/discovery` para análise segura do layout.
- **Frontend criado**: `/app/frontend/src/pages/DropperRobot.js`; menu “Robô Dropper”. Mostra credenciais/navegador/estado,
  limite inicial, modo teste, ações, métricas, produtos capturados e **Prévia Bling** por item antes de importação real.
- **Captura real validada**: login Dropper ok; captura de 5 produtos reais com `PRODDP2023/2089/2416/2439/2471`, preços e estoques.
  Exemplo `PRODDP2023`: variações estruturadas `Rosa=141`, `Azul=144`, `Lilás=142` detectadas da seção “variações inclusas”.
- **Modo seguro**: `dry_run=true` processa e mostra payloads sem criar produtos reais. `dry_run=false` existe, mas não foi usado
  nos testes porque o token Bling estava expirado/requer reconexão.
- **Fornecedor Dropper**: endpoint/ação “Criar fornecedor” implementado para `DROPPER / DROPPING`; criação real ainda depende de
  Bling reconectado.
- **Variações reforçadas no robô JohnDrop/Bling sem mudar o fluxo principal**:
  - Não cria variações quando descrição diz “enviado conforme estoque/disponibilidade”, “aleatório”, “sortido”, “sem opção de escolha”.
  - Não separa códigos/SKUs como variações.
  - Mantém voltagens válidas `110v/220v`.
  - Preserva cores maiúsculas e compostas (`PRETO`, `BRANCO`, `AZUL CLARO`, `ROSA ESCURO`).
- **Marca**: `_extract_brand()` agora identifica marca real por texto/imagem quando seguro; evita capturar campos vizinhos como
  `Categoria`, `Classe`, `Unidade`, `EAN`, `NCM`. Dropper dry-run mostrou marcas como Dropping/Ipanema/BRACOL quando disponíveis.
- **Imagem/IA**: `/app/backend/product_ai_inspector.py` criado como análise opcional de imagens com Emergent LLM Key quando houver
  URLs reais de produto; falha de imagem/IA é graciosa e não aborta enriquecimento. Dropper atual não expôs URLs de imagem reais
  nos 5 produtos capturados; portanto imagem AI não foi chamada no teste.
- **Validação**:
  - Testing agent iteration_14 achou defeitos; corrigidos.
  - Testing agent iteration_15 confirmou correções principais e apontou 2 pendências finais; corrigidas por self-test.
  - Self-test final: `pytest /app/backend/tests/test_dropper_review.py /app/backend/tests/test_worker_gate_and_parser.py /app/backend/tests/test_dropper_unit.py -q` → **45 passed**.
  - Build frontend passou; screenshots desktop/mobile sem overflow; limite `0` vira `1`, `21` vira `20`, sem crash React.
- **Pendências conhecidas**:
  - Reconectar Bling para testar criação real do fornecedor Dropper e importação real.
  - Investigar imagem real do Dropper caso o portal carregue imagens fora do DOM/API atual.
  - Completar paridade 100% com JohnDrop em importação real após Bling reconectado: estoque inicial, variações no Bling, fornecedor,
    enriquecimento IA, multiloja e marketplace end-to-end.

### [2026-10-29] Auditoria Bling segura: revisão antes de excluir + marcas/campos marketplace (agent-tested iteration_18 100%)
- **Pedido do usuário**: produtos cadastrados errado por JohnDrop/Dropper devem ser identificados; exclusão/recriação só após
  revisão. Produtos já existentes no Bling devem ser revistos para aplicar o que foi atualizado hoje: marca e campos importantes
  para exportação de marketplaces com IA quando seguro.
- **Decisão de segurança confirmada via ask_human**:
  - Produto errado: **revisar antes de excluir**.
  - Produtos existentes: **corrigir automático seguro**.
  - Escopo: **catálogo inteiro em prévia**.
- **Backend criado**: `/app/backend/bling_audit.py`, rotas:
  - `GET /api/bling-audit/status`
  - `POST /api/bling-audit/preview/start`
  - `GET /api/bling-audit/issues?kind=all|safe|ai|delete`
  - `POST /api/bling-audit/safe-corrections/start`
  - `POST /api/bling-audit/delete-plan/{issue_id}/approve`
- **Sem exclusão automática**: não existe DELETE de produto Bling no módulo de auditoria. O endpoint de aprovação apenas marca
  revisão e retorna `executed_delete=false`.
- **Correções seguras permitidas**: PATCH no Bling apenas para ações explicitamente previstas em `safe_actions`: `marca`,
  `tipoProducao=T`, `condicao=1`. O robô **não limpa GTIN/EAN**, preço, estoque, dimensões, imagens ou marca existente sem ação.
- **Prévia catálogo inteiro**: quando `full_catalog=true`, `_run_preview()` chama `_fetch_full_products(None)` e pagina até acabar
  o catálogo; em modo parcial interno, usa `max_products`.
- **Fila preservada**: a auditoria não apaga a fila antes de conseguir buscar produtos; falha por Bling desconectado preserva
  decisões anteriores.
- **Critérios de revisão**:
  - Marca ausente recebe ação segura para `Generico` ou marca extraída; marca `Generico` já existente é aceita como preenchida.
  - Medidas exigem altura, largura e comprimento positivos.
  - Produtos com nome muito incompatível com origem JohnDrop/Dropper vão para fila “revisar exclusão”, não são apagados.
  - `needs_ai` sinaliza descrição/categoria/campos que precisam enriquecimento, mas aplicação IA real depende de Bling conectado.
- **Frontend criado**: `/app/frontend/src/pages/BlingAudit.js`, menu “Auditoria Bling”. Mostra métricas, status, itens, filtros,
  alerta de reconexão do Bling, botão de prévia e botão de aplicar marcas seguras desabilitado quando Bling está desconectado
  ou sem itens pendentes.
- **Estado atual**: Bling está `connected=false`, `needs_reconnect=true` por refresh token expirado. A tela mostra “Token Bling
  expirou — reconecte em Configurações”. Varredura real e aplicação real ainda não foram executadas.
- **Validação**:
  - iteration_16 encontrou riscos (marca/GTIN e fila); corrigidos.
  - iteration_17 confirmou segurança, restaram UI/full_catalog; corrigidos.
  - iteration_18: **29/29 backend + 10/10 UI passaram**. APIs públicas/UI sem mocks; mocks apenas em testes isolados para não
    tocar produtos reais.
  - Self-test final após ajuste visual: `pytest ...test_bling_audit*.py -q` → **25 passed**; `yarn build` passou.
- **Próximo passo necessário**: reconectar Bling em Configurações; depois rodar “Gerar prévia catálogo”, revisar resultados e só
  então aplicar “marcas seguras”. Exclusão/recriação permanece bloqueada até nova autorização explícita.

### [2026-10-29] Deploy fix: CrashLoopBackOff por Playwright ausente (agent-tested iteration_19 100%)
- **Erro de deploy reportado**: produção entrava em `CrashLoopBackOff`; `uvicorn server:app` não subia e nginx retornava
  `connect() failed (111: Connection refused)` no `/health`.
- **Causa raiz confirmada por RCA do deployer**: `server.py` importava `stock_sync_bot.py`, que tinha import de módulo no topo:
  `from playwright.async_api import async_playwright`. Como `playwright` não estava em `backend/requirements.txt`, o backend
  morria antes de bindar a porta `8001`.
- **Correção aplicada**:
  - Adicionado `playwright==1.60.0` em `/app/backend/requirements.txt`.
  - Removidos imports top-level de Playwright em `stock_sync_bot.py` e `category_mapping_bot.py`.
  - Playwright agora é importado apenas dentro das funções de automação, com erro legível se a dependência faltar.
- **Validação**:
  - `deployment_agent` pós-fix: **pass / deployment-ready**.
  - Self-check: `python -c 'import server'` → OK; `py_compile` dos módulos afetados → OK.
  - Testing agent iteration_19: **38/38 backend checks passed**; confirmou que `server` importa mesmo com Playwright deliberadamente indisponível.
- **Observação**: este fix resolve o crash de startup/deploy. Fluxos reais que usam navegador ainda dependem de Chromium/runtime
  disponível; o código já tenta instalar/detectar Chromium quando essas rotinas são chamadas.

### [2026-10-30] Bug fix: Auditoria Bling tratava 401 invalid_token como erro bruto (agent-tested iteration_22 100%)
- **Problema reportado pelo usuário**: ao clicar em “Gerar prévia catálogo” na tela `/auditoria-bling`, aparecia um erro cru
  `401: {"error":{"type":"invalid_token"...}}` em “Acontecendo agora”.
- **Causa raiz**:
  - `bling_service.bling_request()` tentava refresh no primeiro 401, mas alguns caminhos retornavam 401 bruto após retry.
  - Em especial: retry por `429` seguido de `401` retornava `httpx.Response` sem marcar `needs_reconnect`.
  - Em “Aplicar marcas seguras”, um `PATCH` que retornasse status 401 podia ser tratado como falha comum, continuar fila e até
    encerrar sem mensagem clara de reconexão.
- **Correção aplicada**:
  - Qualquer 401 persistente agora marca Bling como `needs_reconnect` e levanta `HTTPException` amigável:
    “Token Bling expirou — reconecte em Configurações”.
  - `_friendly_bling_error()` reconhece `HTTPException(status_code=401)` mesmo quando o body é apenas `Unauthorized`.
  - `_run_apply_safe()` interrompe a fila quando GET/PATCH encontra token inválido; fica `state=error`, `failed=1`,
    `safe_applied=0`, sem log falso de sucesso.
  - Frontend mantém botões de prévia/aplicação bloqueados quando `connected=false` ou `needs_reconnect=true` e mostra alerta claro.
- **Validação**:
  - iteration_20 encontrou 2 falhas; corrigidas parcialmente.
  - iteration_21 encontrou 2 caminhos restantes; corrigidos.
  - iteration_22: **20/20 backend + 13/13 UI passaram**.
  - Testes reais destrutivos não foram executados; cenários de token/transporte/DB foram MOCKADOS em testes isolados para não
    reconectar nem alterar produtos reais.
- **Estado operacional**: para usar Auditoria Bling de verdade, reconectar Bling em Configurações e então rodar a prévia.

### [2026-10-30] Conexão Bling fixa/persistente + deploy retomado (agent-tested iteration_24 + deployment_agent PASS)
- **Problema reportado pelo usuário**: “a bling esta se desconectando toda vez”.
- **Causa raiz funcional**: o sistema marcava `needs_reconnect` em 401 de API Bling de forma agressiva. Pela regra correta,
  401 de API deve tentar refresh do access token; a conexão só deve cair quando o refresh token retorna `invalid_grant`.
- **Correção aplicada em `backend/bling_service.py`**:
  - Headers de OAuth/API incluem `enable-jwt: 1`.
  - `save_tokens()` aceita fallback de refresh token anterior quando o Bling não devolve novo `refresh_token`.
  - 401 de API faz refresh uma vez e persiste access/refresh token rotacionado.
  - Se a API continuar 401 após refresh válido, retorna erro temporário “conexão mantida” e **não** marca `needs_reconnect`.
  - Somente `invalid_grant` no refresh marca `needs_reconnect=true` e pede reconexão.
  - `status()` ficou robusto quando `expires_at` estiver ausente.
- **Correção aplicada em `backend/bling_audit.py`**:
  - Mensagens temporárias com “conexão mantida” não viram pedido de reconexão.
  - Erros temporários de Bling interrompem a fila sem falso sucesso, mas preservam a conexão.
- **Deploy blocker também fechado**:
  - `playwright==1.60.0` está em `backend/requirements.txt`.
  - Não há imports top-level de Playwright em `backend/*.py`.
  - Arquivo stray `/app/backend/=3.1.5` removido.
- **Validação**:
  - Testing agent iteration_24: **37/37 backend checks passaram**; confirmou conexão mantida em 401 após refresh válido,
    `invalid_grant` exigindo reconexão, Playwright declarado/imports tardios/import server OK.
  - `deployment_agent`: **PASS / deployment-ready**.
  - `yarn build`: passou com warning antigo não bloqueante em `CreateAd.js`.
- **Deploy**: após usuário recarregar créditos, deploy foi reacionado e enfileirado via deployer (`job_id b6f65791-a287-4ec0-a245-f793d1b65da1`). Aguardar notificação/painel de deploy.

### [2026-10-30] Entrega 1 — Detector inteligente de variações JohnDrop + Dropper (agent-tested iteration_27 100%)
- **Pedido do usuário**: começar pela Entrega 1, somente análise sem aplicar nos robôs/cadastro real. Criar módulo único para
  decidir variações por eixo (`Cor`, `Tamanho`, `Modelo`, `Medida`) com motivo de cada decisão, endpoint e tela de teste.
- **Backend criado**: `/app/backend/variation_detector.py` e endpoint `POST /api/variations/analyze`.
- **Frontend criado**: `/app/frontend/src/pages/VariationAnalyzer.js`, rota `/variacoes`, menu “Detector Variações”.
- **Regra principal**: só recomenda criar variação quando há **2+ opções escolhíveis listadas** no eixo.
- **Bloqueios implementados**:
  - Genéricos: envio aleatório, sortido, conforme estoque/disponibilidade, sem opção de escolha, escolha a critério da loja.
  - Escopo por frase: bloqueia só o eixo citado quando a frase cita cor/tamanho/modelo/medida; bloqueia todos se a frase for genérica.
  - `tamanho único` bloqueia apenas `Tamanho`.
- **Cuidados implementados**:
  - Medidas técnicas (`20x30x10 cm`, peso do produto, dimensões) não viram variação.
  - Capacidades/medidas escolhíveis (`500ml`, `750ml`, `1L`) viram eixo `Medida` quando listadas como opções.
  - Uma única opção não vira variação.
  - `(esgotado)`, `- esgotado`, `sem estoque` geram opção com estoque `0`.
  - Quantidades explícitas com zero à esquerda (`08 und`, `03 und`) são interpretadas corretamente.
  - SKUs/códigos (`TZ-002`, `ABC-123`, `ProdDP...`) não viram variações.
  - Cores compostas (`Cinza com preto`, `Azul Claro`, `Rosa Escuro`) são aceitas.
  - Cabeçalhos inline abreviados (`Cores:`, `Tamanhos:`, `Modelos:`, `Capacidades:`) funcionam no mesmo texto.
  - Seções param corretamente em “Garantia”, próxima seção/eixo etc.
- **Casos de teste**:
  - 15+ casos padrão em `/app/backend/tests/test_variation_detector.py`.
  - Casos reais `TZ-002` e Dropper “variações inclusas”.
  - Regressões do testing agent em `/app/backend/tests/test_variation_analyzer_api_review.py`.
- **UI**:
  - Textarea livre + título opcional.
  - Mostra, por eixo, criar/não criar, motivo, bloqueio, opções, quantidade/estoque e ignorados.
  - É somente leitura: não chama cadastro, não altera JohnDrop/Dropper/Bling.
  - Corrigida corrida assíncrona: resultado antigo não reaparece se o usuário muda texto/título durante uma análise.
- **Validação**:
  - iteration_25 encontrou 9 falhas finas; corrigidas.
  - iteration_26 aprovou backend/UI, com pendência de race condition; corrigida.
  - iteration_27: **41/41 backend + 10/10 UI passaram**; desktop/mobile sem overflow, sem toast cobrindo menu, sem writes de produto.
