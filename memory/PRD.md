# TotyShop Automation — PRD

Atualizado em **2026-11-08**. Histórico anterior preservado integralmente em `CHANGELOG.md`; prioridades anteriores em `ROADMAP.md`, subordinadas ao escopo mais recente abaixo.

## Problema original e público
Automatizar cadastro de produtos JohnDrop no Bling ERP conforme manual TotyShop, com limpeza de títulos, preço por tabela, enriquecimento, fornecedor, variações e multiloja. Expandido para fornecedor Dropper separado, exportação marketplace e auditoria segura. Usuário operador de catálogo brasileiro, conversa em português; prioriza segurança contra erros em massa, clareza operacional e uso econômico de IA dentro dos robôs.

## Solicitação governante
### Login/captura Dropper e histórico indevido — 2026-11-08
- Relato literal: **“o login do Dropper esta falhando, não captura e nem cadastra protudos, fica trabalhando nos que ja existiam”**. Usuário confirmou **Produção — aplicativo publicado**. Escopo login/captura/histórico, não saldos/variações/JohnDrop.
- RCA recebido em `/app/deployer-agent-docs/RCA_3f4a27ae-6198-4d57-a05f-122325772bf2.MD`: proteção Chromium já implantada/funcionando; erro atual ocorre DEPOIS de enviar formulário, que permanece em/login até45s. Sem evidência suficiente para distinguir credencial rejeitada, desafio ou sessão/redirect; produção tinha5produtos antigos (ex.PRODDP2404 de02/11) ainda na lista. Não afirmar que credenciais estão erradas.
- Diagnóstico controlado preview: formulário público carregou1,5s sem submeter senha; UMA tentativa com código antigo autenticou e chegou a/cliente/dashboard, callback200/session200. Credenciais preview válidas naquele momento, não prova do login deprodução. Lista segura de secrets confirmou DROPPER_USERNAME/PASSWORD com slotslive/testseparados, ambos salvos26/10; valores não expostos/alterados. Nenhuma nova senha/conta criada nem solicitada.
- Playbook de autenticação do fornecedor consultado. Novo `dropper_login.py`: login canônico, inputs/botão prontos, sem depender de networkidle; UMA submissão; sucesso exige navegação autenticada + sessão do fornecedor com usuário. Até3leituras de sessão, nunca reenvio da senha. Diferencia credencial recusada, CAPTCHA/MFA(sem contornar),429, indisponibilidade, formulário/sessão não confirmados. Exceções Playwright sanitizadas para não expor valores de fill().
- `_login` preserva contrato boolsucesso/erroseguro, guarda somente resultado/erro/status/data em `dropper_access`; status público e login-test retornam diagnóstico claro. Respostas `/api/auth/*` excluídas de candidatos de produto. Sem mudanças de autenticação própria do app/Bling/JohnDrop.
- Novo `dropper_source.py` + coleção `dropper_captures`: registra tentativa, status,SKUs e identificador/data de captura, SEM apagar histórico. Cadastro padrão semSKUs explícitos aceita SOMENTE o lote da última captura bem-sucedida; captura falha bloqueia fallback para registros antigos. Reparos/SKUs explícitos continuam exigindo releitura real antes de consultar/gravarBling. Pipeline aborta imediatamente em falha de login/leitura vazia; source_refreshed obrigatório antes de qualquer chamadaBling.
- UI distingue leitura atual vs histórico, bloqueia cadastro/reparo após falha de acesso, mostra motivo e mantém histórico identificado. Corrigido indicador enganoso: botão apenas desabilitado NÃO mostra spinner; somente ação realmente clicada fica aria-busy/pending. Captura global que falha contabiliza1falha, não0.
- **UMA captura REAL de1produto no preview com o fluxo novo passou:** run `e69a4d6c-5357-4c06-8009-5937cfe88231`, 08/11/2026 00:39:55–00:40:04UTC; login/sessão confirmados, SKU **PRODDP2439**, processados1/falhas0. Somente leitura do fornecedor e atualização do cache local; não iniciou cadastro/importação, IA, estoque nem outra gravaçãoBling. Relatório `/app/test_reports/dropper_login_capture_real.json`.
- Regressões isoladas **MOCKADAS** passaram: login válido;401;desafio sem submissão; falsa navegação autenticada sem sessão; limite3leituras/1submissão; histórico preservado; captura falha bloqueando cadastro automático; login/refreshvazio abortando antes de processar cache; falta de leitura confirmada impedindoBling; lote novo excluindoSKUs antigos. Script `/app/backend/tests/test_dropper_login_source_manual.py`, relatório `/app/test_reports/dropper_login_source_manual.json`. Compilação/Ruffpassed. Sem testing agent nem IA.
- UI verificada com Playwright1920x800 e390x844, overflow[]em ambos. Captura REAL aparece “Capturado nesta leitura”. Falha/loginHTTP da UI **MOCKADOS**: botões bloqueados semspinner, sóclicado mostra progresso, histórico claro e nova captura permitida. Nenhum login/cadastroreal nos testesUI.
- **Limite/P0:** correção nova de login/procedência/UI está no preview; produção precisa recebê-la e ter acesso conferido. Causa exata da sessão não avançar em produção NÃO está comprovada; se o novo diagnóstico mostrar invalid_credentials, usar cartão seguro de secrets, nunca pedir senha no chat. Não afirmar que cadastro realBling/produção foi validado nesta intervenção.
- **P1:** retomar revisão dos demaisestoques apenas após login/captura estáveis e escopo autorizado, sem lote agora. **P2/sugestão:** histórico visual por tentativa separando acesso, leitura e envio.

### Chromium ETXTBSY ao capturar Dropper — corrigido e verificado no preview em 2026-11-08
- Usuário reportou **“ao pedir para capturar produtos na dropper apareceu esta mensagem”** com screenshot de `https://bling-product-robot.emergent.host/dropper`: `BrowserType.launch: spawn ETXTBSY`, executável `/pw-browsers/chromium_headless_shell-1223/chrome-linux/headless_shell`; processados/conferidos/falhas0. Ambiente explícito no anexo; não foi re-perguntado.
- RCA produção confirmou corrida entre3instaladores não coordenados (startupPopen, endpointinstallPopen, helperasync) e prontidão baseada apenas em arquivo existir. Binário podia ser executado durante escrita. Logs de boot23:59:54/00:00:31/00:02:18 confirmam instalação runtime. Não é problema de estoque/variações.
- **Descartada hipótese de frontend produção apontar preview**: RCA verificou bundlemain.64a639e1.js contendo somente URLprodução e reescrita automática de.env no build. Captura aconteceu em produção. Não transferir a culpa para escolha de ambiente do usuário.
- Novo `chromium_runtime.py`: flock único entre processos no cache configurado; todos os pedidos de instalação usam coordenação comum; arquivo executável + marcador oficial `INSTALLATION_COMPLETE` antes de considerar pronto. Uma task compartilhada para pedidos background. Installer aguarda/consome stdout+stderr, checaexitcode e encerra próprio grupo de processos em cancelamento/timeout antes de liberar lock.
- `server.py` startup e endpoint instalação agora enfileiram helper comum, sem Popen independentes. Em `johndrop_bot.py` foram alterados SOMENTE helper Chromium e status, não regras de negócio. `dropper_bot.py`3aberturas e `dropper_capture.py`1abertura usam lançamento protegido, espera lock e retry SOMENTE ETXTBSY com espera limitada. Caminho via localizador e flags existentes preservados.
- Mantidos instalação **sob demanda**, comando `python -m playwright install chromium`, cache/padrão `/pw-browsers`, SDKlazyimports; nenhum Dockerfile/env/credencial/estoque/variação/preço alterado. Nenhum robô/captura/login fornecedor iniciado para testar.
- Validação passou: extrator parcial NÃO é pronto;3chamadores concorrentes geram1instalador; erroETXTBSY na1ªabertura seguido de2ªaberturaREAL doChromium e página vazia; APIpreview retornou installedTrue/installingFalse/matches_expectedTrue. Concorrência/download/primeiroerro **MOCKADOS somente na validação**; navegador final REAL. Zero chamadas fornecedor/Bling e zero alteração de produtos.
- Teste `/app/backend/tests/test_chromium_runtime_manual.py`, relatório `/app/test_reports/chromium_runtime_manual.json`. Compilação passou; RuffF811/F821 nos arquivos envolvidos e F841 nos arquivosnovos passou. Duas atribuições não usadas preexistentes emDropper(raw_text,price_matches) não foram alteradas para manter escopo. Não executado testing agent.
- **P0 próximo:** aplicar versão corrigida na produção quando solicitado e conferir captura publicada. Esta intervenção não executou deploy. **P1:** revisão de outrosSKUs de estoque continua pendente; não iniciar lote. **P2/sugestão:** indicador visual de preparação do navegador usando campo `installing` agora disponível na API.

### Novo relato — PRODDP2023, causa identificada e correção isolada validada
- Após publicar, usuário enviou2screenshots e confirmou **“Produção — aplicativo publicado”**. Bling: Rosa141, Azul0, Lilás0; fonte Dropper: Rosa(PRODDP2024)141, Azul(PRODDP2025)143, Lilás(PRODDP2026)142, total426. SKU paiPRODDP2023. É quantidade explícita por cor, NÃO repartir426igualmente nem reaproveitar Azul144 do cache antigo.
- Diagnóstico produção enviado via deployer debug, aceito/enfileirado no job `b6f65791-a287-4ec0-a245-f793d1b65da1`; **aguardando retorno RCA**. Pedido somente leitura: revisão publicada, logs/dropper_runs/current_progress, onde parou após Rosa, possíveis4xx/timeout/errocheckpoint/concorrência. Não afirmar ainda que causa é timeout ou cálculo.
- Retorno posterior recebido foi apenas `Deploy Output / outcome:Clean` para a URL de produção, sem diagnóstico doSKU2023. Confirma publicação, NÃO confirma correção do estoque. RCA reenviado com `intent:debug`, explicitamente sem novo deploy/mutações; novamente aceito/enfileirado no mesmo job. Aguardar resposta contendo causa/etapa/logs, não tratar confirmação de deploy como solução.
- Código preview conferido: `sync_product_stock` valida plano e saldos de todos os filhos, grava sequencialmente e pode interromper em erro de POST/GET/checkpoint. Nenhuma alteração implementada para este novo relato até o retorno de produção; nenhum saldo/cadastro modificado.
- Escopo continua somente estoque Dropper, sem JohnDrop/variações/Chromium/IA. Autorização anterior foi consumida no único testePRODDP2416; não gravar PRODDP2023 nem executar importação completa sem autorização específica. Não executar testing agent.
- RCA finalmente recebido em `/app/deployer-agent-docs/RCA_a5c3bd46-8a74-48c4-bc13-d1a5a11ba990.MD`: produção consultada sem coleções de aplicação/logs disponíveis; mecanismo confirmado no código, erro exato não recuperado lá. NÃO concluir que o usuário errou o ambiente apenas por ausência de histórico.
- **Causa exata encontrada por leitura do histórico disponível no preview**, sem escrita: run `cd90bb3a-2edb-4939-9c6a-b1e5eea05eda`, updated_at2026-11-07T23:26:53.122480+00:00, itemPRODDP2023 actionpartial/stagestock_requested. RosaBl ing16731712992 confirmou141; alvoAzul16731712993 quantity143 falhou com **“Saldo não gravado (HTTP 429); não repetido automaticamente.”** Lilás não foi processado porque a exceção interrompia o loop.
- Corrigidos SOMENTE `dropper_stock.py` e agregação de resultados de estoque em `dropper_pipeline.py`: exceção por filho gera pendência explícita e permite próximos; pausa3s após429 antes do próximo filho; POST recusado NÃO é repetido. GET de confirmação após gravação tolera saldo atrasado com até4leituras/esperas0,0.5,1,2s. Checkpoint separa stocks confirmados de stock_errors; actionpartial/review e stock_confirmedFalse se houver qualquer falha, sem contar erro como saldo conferido na UI existente.
- **Uma validação isolada, APIs MOCKADAS, sem nenhuma chamada/escrita real**, usando exclusivamente cenárioPRODDP2023: Rosa já141 não reenviada; Azul POST429 registra pendência143; Lilás recebe142 e confirma após leitura inicialmente atrasada. DoisPOSTs simulados distintos, nenhum replay; resultados2confirmados+1pendente, partial e checkpoint corretos. Compilação/Ruff passaram. Relatório `/app/test_reports/dropper_stock_partial_manual.json`; reprodução `/app/backend/tests/test_dropper_stock_partial_manual.py`. Não executado testing agent.
- Esta correção nova de código está apenas no preview. Usuário autorizou explicitamente **“Sim, corrigir somente esse SKU”** (PRODDP2023) e perguntou **“Depois vai corrigir os outros?”**. Resposta: depois revisar os demais, sem executar lote agora. Executada UMA correção real sóPRODDP2023, relendo a fonte (não fixar quantidades do print/cache), sem importação completa ou alterações de cadastro; antes dela, robôs preview/bulk idle e Chromium disponível.
- Script operacional `/tmp/dropper_stock_one_sku.py` agora está restrito aoPRODDP2023, saída `/app/test_reports/dropper_stock_proddp2023_repair.json`; relatório anteriorPRODDP2416 preservado. Não repetir nenhum script após execução sem verificar resultado e autorização.
- **CORREÇÃO REAL CONCLUÍDA E VERIFICADA** em2026-11-07T23:54:32UTC: paiBl ing16731711524, depósito14888016108. Fonte atual releu Rosa141/Azul143/Lilás142. Antes Bling: pai0, Rosa141, Azul0, Lilás0. Depois: pai0, Rosa141(inteiramente preservado, semPOST), Azul143, Lilás142. **Total426**,3saldos conferidos, `stock_errors:[]`, `non_stock_changes:[]`, statuspassed. Somente2POSTs de balanço, umAzul/umLilás, sem reenvio. Nenhum produto/variação/foto/preço/JohnDrop alterado e nenhum outroSKU processado nesta autorização.
- Próximos: revisar/listar demaisSKUs com pendência antes de solicitar escopo de correção dos saldos; NÃO executar lote sem autorização. Ajuste de resiliência do robô continua somente no preview, ainda não publicado neste ciclo; saldoERP doPRODDP2023 já é REAL e compartilhado entre ambientes. Backlog de variações JohnDrop continua fora do escopo. Sugestão: conferência antes/depois porSKU para próximos reparos.

### Estoque Dropper — ajuste isolado e único teste manual em 2026-11-07
- Pedido: **“Corrija SOMENTE o estoque do Robô Dropper usando a mesma lógica do JohnDrop. Não altere variações nem o JohnDrop. Não execute testing agent; faça no máximo 1 teste manual com 1 SKU e me mostre o resultado.”** Usuário autorizou atualizar1SKU real e reforçou: **“use o mesmo tipo de divisão do estoque caso tenha conforme informação no proprio produto na Droppe”**.
- Alterações limitadas a `dropper_stock_plan.py` (novo cálculo/mapeamento de saldos), `dropper_stock.py` e trechos de estoque em `dropper_pipeline.py`. JohnDrop, detector/criação de variações, Chromium, frontend e autenticação não editados. `stock_entries` é cópia separada com quantidades calculadas, sem mudar nomes/eixos do plano de variações.
- Regra: quantidades explicitadas pela fonte prevalecem; esgotados mantêm0; somente restante do total confirmado é dividido entre opções sem quantidade, com resto inteiro na ordem da fonte (mesma distribuição balanceada do JohnDrop). Total desconhecido não vira zero; conflito de soma ou correspondência ambígua bloqueia saldo. PaiV não recebe o total dos filhos nem é zerado por inferência de saldo agregado.
- Execução dos saldos: preflight de todos os destinos, depósito padrão único, POST `/estoques` operaçãoB apenas quando saldo difere; GET após cada gravação. Timeouts/transporte são reconciliados por leitura, sem repetir POST. Checkpoints existentes registram planejamento/saldos/etapas e falhas. Filhos existentes podem ter estoque corrigido mesmo quando não há decisão de criar variações.
- **ÚNICO teste manual real concluído**, exclusivamente SKU pai `PRODDP2416`, Bling16731190880 e seus9filhos já existentes. Fonte relida com navegador às23:09UTC; execução finalizou23:10UTC. Depósito14888016108. Antes: pai0 e todos9filhos0. Depois: tamanhos34=10,35=9,36=10,37=6,38=9,39=8,40=10,41=10,42=10. **Total confirmado82**, pai permaneceu0. Foram9POSTs de saldo, um por filho, sem nenhum reenvio.
- Bloqueio do teste permitia somente GETs e POST `/estoques` para esses destinos; proibiu PATCH/PUT/DELETE/criação e repetição por ID. Conferência final dos9saldos e campos protegidos passou: `non_stock_changes:[]`. Nenhum segundo SKU ou segunda execução; sem testing agent/IA. Compilação e RuffF811/F821/F841 passaram. Relatório: `/app/test_reports/dropper_stock_single_sku.json`; script operacional único `/tmp/dropper_stock_one_sku.py` (não repetir).
- Limites: o cenário real testado possui quantidades explícitas para todos os tamanhos; distribuição de restante implementada, mas não recebeu outro teste em respeito ao limite. Não executar importação completa como reteste, pois alteraria outros campos fora do escopo. Os saldos do Bling são reais e já foram atualizados; o código novo foi aplicado somente ao preview, posterior à publicação Chromium feita pelo usuário.
- P0 fora deste pedido: regressões de variações JohnDrop continuam pendentes, não foram corrigidas aqui. P1: aplicar/validar versão corrigida em produção quando solicitado. P2/sugestão: histórico compacto de saldo anterior→novo e origem da quantidade para conferência do operador.

### Chromium — ajuste restrito concluído no preview em 2026-11-07
- Último pedido explícito: aplicar sem perguntas `os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "/pw-browsers")` no início de `server.py`; passar `executable_path=_find_chromium_binary()` em todas as aberturas Chromium de `johndrop_bot.py`, `dropper_bot.py`, `dropper_capture.py` e `category_mapping_bot.py`; adicionar `PLAYWRIGHT_BROWSERS_PATH=/pw-browsers` ao `backend/.env`. Não mudar instalação sob demanda; não executar testing agent.
- Aplicadas exatamente essas alterações e imports necessários: **8 chamadas** cobertas (2 JohnDrop, 3 Dropper, 1 captura Dropper, 2 categorias). Nenhuma alteração de estoque, variações, autenticação, instalação Chromium ou Dockerfile. Backend reiniciado pelo supervisor após inclusão da variável não secreta.
- Verificação leve sem agente: compilação dos 5 arquivos Python; conferência das 8 chamadas; abertura REAL do Chromium pelo localizador, execução JavaScript em página vazia e fechamento; GET público `/api/system/chromium-status` com `installed:true`, `matches_expected:true`. Nenhum robô iniciado, login de fornecedor executado ou produto alterado para testar.
- Checagem automática de conclusão apontou2F811 preexistentes no teste `test_dropper_final_review31.py`: fixture pytest importada e injetada como argumento. Importação explicitada `safe as safe` (reexport), sem mudar fixture, assertivas ou lógica do aplicativo; conferência RuffF811 passou.
- RCA de produção recebido (job `b6f65791-a287-4ec0-a245-f793d1b65da1`): Chromium não embutido na imagem, download runtime em armazenamento efêmero a cada pod; ausência de OOM. **A instalação sob demanda foi preservada conforme último pedido, portanto permanece a espera pelo download em pods novos.** Não afirmar causa estrutural resolvida nem validação/publicação desta alteração em produção.
- P0 pendente fora deste ajuste: regressões JohnDrop reproduzidas com descrições reais `CELL-11068LR44` (lista técnica virando Modelo) e `B125A-P18Sortido` (aviso de cores aleatórias ignorado); estoque Dropper `PRODDP2416` precisa de comparação com Bling. Fonte em cache deste último informa total82 e tamanhos34–42 com saldos10,9,10,6,9,8,10,10,10; não usar cache para gravação.
- Contenção anterior: robôs JohnDrop/Dropper parados; RCA produção informou nenhum bulk running e8 itens `enrich_pending.processing` órfãos de reinício. Não retomar/reconciliar automaticamente. Nenhuma correção em massa ou exclusão autorizada nesta intervenção.
- P1: verificar comportamento em produção após atualização; P2: melhorias de diagnóstico/prontidão do navegador, sem modificar agora a instalação sob demanda. Escopo anterior de Dropper abaixo é histórico e não significa job ainda ativo.

### Continuação Dropper — trabalho ativo (não considerar concluído até conferir resultado)
- Usuário reportou Dropper incompleto **nos dois ambientes** e autorizou **“corrigir tudo”**; depois enviou **“Credits Recharged. Please Continue.”** duas vezes. Não repetir perguntas de escopo/ambiente.
- Escolhido completar Dropper→Bling, em vez de criar outro fluxo de publicação direta por plataforma. NÃO há autorização para excluir produtos/imagens curadas ou publicar anúncios novos.
- NOVOS módulos: `dropper_facts.py`, `dropper_capture.py`, `dropper_content.py`, `dropper_images.py`, `dropper_stock.py`, `dropper_pipeline.py`. `dropper_bot.py` delega ao pipeline completo, antigo cadastro básico removido.
- Captura: regex `logo` apagava links contendo `catalogo`; corrigida. Fonte relida antes de cada execução, fotos públicas verificadas, título/descrição/ficha técnica/NCM/marca/EAN válido extraídos sem inventar fiscal/peso/embalagem. Tamanhos numéricos33–43 reconhecidos.
- SKU real de referência **PRODDP2404**, produto Bling **16731137462**; fonte tinha6fotos, marcaMonseg, NCM6404.11.00, EAN2005400969580, custo37.65, preço tabela85.50, estoque155 (antes161),11tamanhos com quantidades9,10,19,15,24,26,24,13,5,7,3. Quantidades mudam: SEMPRE reler fonte antes de corrigir.
- Ao inspecionar Bling real, pai já estava formatoV com11filhos,12fotos internas; filhos tinham24fotos, cloneInfoTrue e saldo0. Isso veio de ações anteriores/da produção enquanto o trabalho estava ativo; não assumir produto vazio.
- Fotos comparadas por conteúdo (ImageHash + Pillow, inclusive reencoding), não só quantidade/URL; fontes já presentes não reenviadas. URLs assinadas S3 NÃO devem ser impressas em logs/chat. Nenhuma foto antiga removida. Dependência ImageHash instalada via pip; requirements atualizado por pipfreeze.
- Preserva snapshots dos filhos **antes do PATCH do pai**, pois cloneInfo propaga mudanças; depois snapshots/pontos de progresso persistidos em `dropper_before_changes` e `dropper_runs`. Resultados antigos só aparecem como histórico explícito após reinício, nunca como resultado de erro atual.
- Estoque: endpoint real `/estoques/saldos/{deposito}` retorna **saldoFisicoTotal**, não saldoFisico; corrigido (zero válido, ausência desconhecida). SaldoB apenas quando diferente, leitura após gravação. Depósito padrão real único é Geral; demais depósitos fulfilment não devem ser zerados.
- `precoCusto` não existe no topo do GET produto real: custo aplicado/verificado em produtos/fornecedores. Vínculo fornecedor validado por GET, código/padrão/custo.
- Criar filhos Dropper usa `create_variations(...,apply_stock=False,clone_info=False,copy_images=False,retry_mutations=False)`; não usa cópia legada que esvazia arrays. Novos cadastros bloqueados sem foto/preço/estoque ou quantidades de variação confirmadas. Existentes com divergências ficam para revisão.
- Login: houve intermitência por prontidão do portal; login agora aguarda formulário/navegação e networkidle antes de preencher, uma única submissão, sem contornar CAPTCHA/MFA. Credenciais NÃO alteradas. Teste HTTP200+okFalse agora erro, não sucesso.
- IA: biblioteca instalada emergentintegrations0.1.2 não suporta TextDelta/stream_message. Usado send_message NÃO streaming para tarefa JSON de bastidor, conforme pedido explícito ao playbook. Prompt com exemplo exato short/bullets; parser normaliza aliases realmente observados description/features/characteristics. **Teste real de IA finalmente passou**, cache evita segunda chamada. NÃO rodar `test_dropper_real_ai_review31.py` em suíte automática: é teste pago de uma chamada.
- UI `/dropper`: filtro SKUs, Prévia completa/Cadastrar e completar, Conferir/Corrigir cadastrados, galeria visível, avisos/peso/dimensões ausentes, resultado histórico datado, falhas de consulta visíveis. Galeria6fotos reais verificada em1920×800 e390×844, sem overflow.
- Testing iteration30/31/32 acharam problemas; corrigidos. Último reteste **71/71** (`test_dropper_pipeline_review30.py`, `test_dropper_final_review31.py`, `test_dropper_confirmation_review32.py`) em `/app/test_reports/pytest/dropper_final_fixed.xml`; anteriores12regressõesJohnDrop+5públicos+UI6/6 e IAreal1/1 passaram. Fixtures atualizadas para exigir retry_mutationsFalse e snapshots pai+filhos, não para esconder bugs.
- **Primeira correção real autorizada de1SKU** retornou HTTP504 no PATCH do pai. Leitura posterior comprovou TODOS os campos pretendidos já gravados,12fotos mantidas e6fotos da fonte correspondentes por hash exato; não repetir por cegueira. Estoques ainda não haviam sido atualizados nessa tentativa.
- Correção final: `_patch` GET antes e pula se já correto; depois de504 verifica GET em vez de reenviar. Mesma confirmação pós5xx para saldo. Bling wrapper agora tem `retry_mutations=True` default preservando JohnDrop; TODAS as mutações Dropper passamFalse para impedir reenvio oculto401/429. GET/OAuth proativo mantidos, sem mudar chaves.
- **HISTÓRICO, NÃO ESTÁ MAIS EM EXECUÇÃO:** foi retomado `POST /api/dropper/import/start` para1SKU `PRODDP2404`, dry_runFalse/repair_onlyTrue, após71testes. Handoff posterior registra resultado parcial,12fotos e estoques filhos verificados; robôs depois interrompidos para conter regressões. Em2026-11-07, antes do ajuste Chromium, `/api/dropper/status` confirmou `state:idle`.
- Próxima consulta: `GET /api/dropper/status`. Ao imprimir resultados, selecionar sku/action/issues/stocks/photos/variation_plan; NÃO imprimir image_urls assinadas. Se ainda running, pode ler `db.dropper_runs.current_progress` para etapa (sem URLs/segredos). Se parcial, confirmar estado real antes de repetir qualquer gravação.
- A produção foi publicada pelo usuário durante o desenvolvimento; não afirmar que a versão final foi publicada/testada lá. Nenhum novo deploy foi solicitado neste trabalho. Dados ERP corrigidos pelo preview são reais/compartilhados com o Bling.

Último pedido: **“pode continua”**, autorizando continuar as entregas do handoff:
1. Integrar detector de variações dentro dos robôs JohnDrop/Dropper, além da tela somente leitura.
2. Auditoria NCM/atributos **somente leitura**, lista × detalhe × planilha, em 3 SKUs reais. Não corrigir fiscal antes de revisão.
3. Exportar produtos para múltiplas plataformas/lojas Bling com filtros, pendências, progresso, parar/retomar e arquivos honestamente rotulados.
Google Sign-In e Gemini foram pedidos anteriormente, mas finalidade/escopo ficaram pendentes. Não implementados neste ciclo. Nenhum deploy solicitado neste ciclo.

## Arquitetura e infraestrutura
- React/CRACO JavaScript, Shadcn/Tailwind e FastAPI + MongoDB; preservar identidade visual TotyShop.
- Backend supervisor-managed `8001`, frontend `3000`, rotas backend `/api`; não iniciar uvicorn manualmente.
- API frontend usa `REACT_APP_BACKEND_URL`; Mongo usa somente `MONGO_URL` e `DB_NAME` preconfigurados.
- Preview e produção distintos; obter endereço atual de preview da variável, nunca confiar no handoff.
- Bling API v3 via `bling_service.py`, tokens persistidos e refresh. Não alterar OAuth/segredos sem playbook.
- JohnDrop/Dropper usam Playwright lazy imports; requisitos incluem pacote e Chromium runtime.
- Enriquecimento existente Claude via Emergent; novos detector/auditoria/fila não gastam IA.
- Sem autenticação de usuário nova neste ciclo; credenciais existentes não alteradas.

## Regras permanentes
- Nunca gravar SKU em `idProdutoLoja`/“ID da Loja”; ID fornecedor JohnDrop tem finalidade própria.
- Não disparar lote global sem verificar job existente. Não excluir/recriar catálogo automaticamente.
- `(esgotado)` permanece como opção com saldo zero. Quantidade desconhecida não equivale a zero confirmado.
- Variar somente eixos com 2+ opções escolhíveis. Bloqueios por eixo preservam outros eixos válidos.
- Não inventar produto cartesiano quando o fornecedor não comprova combinações; encaminhar para revisão.
- Fotos não provam opção escolhível e não podem remover esgotados nem sobrescrever decisões do texto.
- Produtos existentes com variações e filhos são preservados pelo novo fluxo. Lotes de produtos antigos apenas analisam variações.
- Auditoria Bling segura preexistente aplica apenas ações previstas; exclusão aprovada apenas registra revisão, sem DELETE.
- Shopee Guard/API permanece desativado; exportar planilha Shopee é outro recurso, sem OAuth Shopee.
- Publicação por loja não pode ser presumida de um vínculo multiloja. Suporte de anúncios varia por integração.
- Fiscal/NCM/GTIN exigem revisão; achados não são autorização para correção automática.
- Dados Mongo devolvidos devem excluir `_id`; não expor tokens/senhas/chaves.

## Entregas implementadas em 2026-11-06

### 1. Detector integrado aos robôs
- `robot_variations.py`: plano central explica eixos, opções, bloqueios, revisão, preservação e resultado.
- Usa `variation_detector.py` em cadastro/enriquecimento JohnDrop e criação nova Dropper; analisador `/variacoes` continua somente leitura.
- Worker de novos JohnDrop e enriquecimento manual individual optam por criação. `enrich_product_by_sku` usa default seguro `allow_variations=False`; bulk e `complete_existing_product` não criam variações.
- Conferência GET atual antes de escrever; falha na leitura nunca substituída por estado antigo. Pai V/filho preservado.
- Novas variações usam eixos explícitos Cor/Tamanho/Modelo/Medida e SKUs descritivos; casos multi-eixo ambíguos são pendência.
- TZ-002 preservado (8,3,2,8,8,2,0,0) e Dropper PRODDP2023 (Rosa141/Azul144/Lilás142).
- Correções adicionais: HTML, capacidades com vírgula decimal e limites de seção para Modelo:Sentado não capturar prosa do PRODDP2089.
- Saldo parcial não duplica total: quantidades explícitas primeiro e apenas restante distribuído.
- Falha POST estoque/depósito gera plano review; não há sucesso falso baseado somente em filhos criados. Enrich retorna partial/needs_review; worker não repete automaticamente.
- Decisões persistem em `robot_variation_decisions`; mostradas em `/dropper`, prévia e histórico `/bling`, incluindo erros de saldo.
- Cadastro/importação/estoque reais NÃO executados nos testes. Produção ainda requer atualização explícita e validação pelo usuário.

### 2. Auditoria somente leitura de exportação
- Backend `export_audit.py`; UI `/auditoria-exportacao`.
- `GET /api/export-audit/sample-skus`; `POST /api/export-audit/report` exige exatamente 3 SKUs distintos.
- Comparação campo a campo lista/detalhe/planilha, origem herdada de pai explicitada, filhos com próprios SKU/preço/saldo.
- Coordenadas reais Shopee/Amazon `Modelo!…`; Magalu `PRODUTO!…`, `ESTOQUE!…`, `PREÇO!…`, com offsets multi-SKU.
- Cache é identificado e não apresentado como Bling atual. Download JSON; nenhuma correção ou chamada IA.
- **Três SKUs reais consultados com sucesso**: KA-329-5G, ZSS-011, CON-7434.
- NCM detalhe → planilha: `8544.42.00 → 85444200`, `9505.10.00 → 95051000`, `9504.50.00 → 95045000`.
- Achado: esses NCMs existem no detalhe, não na listagem. O PATCH de enriquecimento não envia tributacao/ncm.
- **Riscos legados documentados, NÃO corrigidos sem autorização**: enriquecimento envia GTIN/GTIN embalagem vazios; modelos Shopee/Amazon usam defaults fiscais (p.ex. CSOSN102) e peso/medidas de fallback. Categoria Shopee fica pendente; Amazon é modelo de ofertas.

### 3. Fila Exportar produtos
- `product_exports.py` + `export_profiles.py`; UI `/exportar-produtos`, `ExportJobStatus.js`.
- Seleção múltipla Shopee/Amazon/Kwai/Magalu e lojas reais de `/canais-venda`; “Todas as lojas”. Leitura validada com 57 lojas.
- Filtros SKU, fornecedor, limite 1–20 e somente estoque confirmado. Sem estoque confirmado a linha fica pendente/excluída pelo filtro, não vira zero fictício.
- Coleções `product_export_jobs` e `product_export_snapshots`; exclusão mútua por índice unique parcial active e retomada por atualização condicional.
- Parar conclui item atual e pausa; retomada preserva snapshots prontos, reprocessa falhas. Reinício deixa fila pausada, não dispara publicação.
- Downloads usam apenas snapshot, sem reconsultar Bling/IA; >50 linhas preservadas; metadata ZIP normalizada para bytes estáveis.
- Arquivo por destino + arquivo de pendências; todos rotulados para revisão. Kwai/genérico são arquivos de conferência NÃO OFICIAIS.
- Nenhuma publicação automática implementada; não foi inventado endpoint de exportação Bling universal.
- Shopee template corrigido tecnicamente (activePane inválido); arquivos abrem em openpyxl. Eixos Modelo/Medida preservados; filhos ausentes não inventados quando Bling já retorna filhos; linhas vindas só da descrição têm origem e saldo não confirmado explícitos.
- Endpoints: `GET /api/product-exports/destinations`, `POST|GET /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/stop|resume`, `GET /jobs/{id}/files/{destino|pending}` sob prefixo `/api/product-exports`.

## Verificação e limites
- iteration28 inicial encontrou 7 falhas + achados; todas corrigidas. Reteste main: **76 testes locais + 6 públicos = 82 passaram**.
- Público: auditoria real3SKUs nos3modelos, 62 downloads (61destinos + pendências), arquivos válidos e conteúdo estável.
- iteration29: **19 novos testes focados passaram duas vezes**; estoque parcial, worker sem retry, filtros, origem, células Magalu e filhos.
- UI funcional passou; pendência menor SKU/horário mobile corrigida e self-test screenshot em **1920×800 e390×844**, sem overlap/overflow.
- Escritas externas foram **MOCKADAS APENAS NOS TESTES ISOLADOS**; logs/stats sintéticos usados somente no navegador para testar partial. Integrações do app não são mockadas. Não foram executados cadastro, estoque, fornecedor, scrape, login ou publicação reais.
- `yarn build` passou; warning legado de hook em CreateAd não alterado.
- Relatórios: `/app/test_reports/iteration_28.json`, `iteration_29.json`, `pytest/iteration28_fixed_public.xml`, `pytest/iteration_29_focused.xml` e testes `test_delivery28_*`, `test_delivery29_focused.py`.
- Testado no preview; ainda não confirmado pelo usuário em uso real nem publicado neste ciclo.

## Próximos passos
Ver `ROADMAP.md`: revisar achados fiscais/GTIN antes de autorizar correções; validar primeiro cadastro real controlado; fornecer modelo oficial Kwai se quiser upload homologado; definir escopo Google/Gemini.