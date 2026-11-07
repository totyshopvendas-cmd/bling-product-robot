# TotyShop — próximos passos

Atualizado: 2026-11-07. Contexto e estado em `PRD.md`; histórico integral em `CHANGELOG.md`.

## Prioridade mais recente — escopo restrito
- Estoque Dropper corrigido isoladamente;1teste real autorizado em PRODDP2416 passou (9filhos0→82unidades no total, pai0). NÃO repetir teste nem executar outroSKU; relatório `test_reports/dropper_stock_single_sku.json`.
- Código de estoque novo no preview; publicação anterior do usuário era do ajuste Chromium. Nenhuma publicação nova solicitada/executada neste ciclo.
- Variações JohnDrop CELL-11068LR44/B125A-P18Sortido continuam pendentes, fora do escopo atual. Não alterar/retomar robôs para testar sem autorização.
- Não executar lote ou importação completa para conferir estoque: isso grava fotos/campos fora do pedido atual. Futuro: histórico compacto antes/depois dos saldos e origem da quantidade.

## P0 — revisão/validação, sem execução automática
- Usuário revisar auditoria real dos SKUs KA-329-5G, ZSS-011, CON-7434 em `/auditoria-exportacao`.
- Decidir correções fiscais e preservação de GTIN: legado apaga GTIN no enriquecimento; templates possuem defaults fiscais/peso/medidas. NÃO alterar sem aprovação após relatório somente leitura.
- Validar 1 cadastro/enriquecimento JohnDrop e 1 novo Dropper com autorização, Bling atual, origem real, estoque, fornecedor e imagens. Testes deste ciclo não executaram writes reais.
- Nenhum deploy foi solicitado/executado neste ciclo; funcionalidades novas apenas verificadas no preview.

## P1 — entregas concluídas aguardando usuário
- Variações: integração robôs testada, bloqueios/quantidades/esgotado/partial; usuário conferir prévia.
- Exportar produtos: escolher destinos e revisar pendências/arquivos; não enviar automaticamente aos portais.
- Homologar upload dos modelos atuais nos portais; Shopee exige categoria oficial, Amazon modelo de ofertas exige catálogo reconhecido.
- Obter modelo oficial Kwai/lojas genéricas; hoje são planilhas de conferência NÃO OFICIAIS, não homologadas.
- Produtos com múltiplos eixos sem combinações comprovadas ficam em revisão. Futuro permitir comprovar combinações por SKU do fornecedor sem cartesiano presumido.
- Confirmar em uso real conexão Bling persistente corrigida anteriormente; não desconectar por401 transitório.
- Dropper: paridade ampliada com JohnDrop (enriquecimento IA, imagens, multiloja e estoque simples inicial) ainda requer validação/escopo adicional. Novo ciclo integrou variações, não prometeu paridade completa.

## P2 — backlog pendente de finalidade/escopo
- Emergent-managed Google Sign-In: pedido anterior, escopo de acesso não confirmado; não implementado.
- Gemini AI Models: playbook anterior, caso de uso ainda não confirmado; não implementado neste ciclo.
- Avaliar publicação via anúncios Bling por integração específica; nenhuma API universal presumida. Atual fila só gera arquivos.
- Evoluir módulos grandes legados por extração gradual de serviços, sem alterar contratos fora do escopo.
- Shopee Guard/API permanece desativado; não retomar sem pedido explícito.

## Sugestão de melhoria
Usar o modelo oficial Kwai para transformar seu arquivo de conferência em uma exportação homologável, mantendo a fila de pendências.