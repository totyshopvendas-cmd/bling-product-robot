# TotyShop Automation — PRD

Atualizado em **2026-11-06**. Histórico anterior preservado integralmente em `CHANGELOG.md`; prioridades em `ROADMAP.md`.

## Problema original e público
Automatizar cadastro de produtos JohnDrop no Bling ERP conforme manual TotyShop, com limpeza de títulos, preço por tabela, enriquecimento, fornecedor, variações e multiloja. Expandido para fornecedor Dropper separado, exportação marketplace e auditoria segura. Usuário operador de catálogo brasileiro, conversa em português; prioriza segurança contra erros em massa, clareza operacional e uso econômico de IA dentro dos robôs.

## Solicitação governante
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