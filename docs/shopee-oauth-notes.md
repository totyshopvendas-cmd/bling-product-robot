# Shopee Open Platform — notas verificadas

Fonte oficial consultada em 2026-12-10:

- Authorization and Authentication: https://open.shopee.com/developer-guide/20
- Open Platform overview: https://open.shopee.com/developer-guide/4

## OAuth de produção no Brasil

Para um app `Seller In House System`, a documentação informa que não há necessariamente um botão `Authorize` no console. O link deve ser gerado pelo próprio sistema usando:

- URL fixa: `https://open.shopee.com.br/auth`
- `partner_id`
- `auth_type=seller`
- `redirect_uri`
- `response_type=code`
- `state` opcional e imprevisível para proteção CSRF

O domínio de `redirect_uri` precisa coincidir com o domínio Live cadastrado no App. Após a autorização, a Shopee redireciona com `code` e `shop_id`.

O código é trocado no endpoint oficial de produção:

`POST https://partner.shopeemobile.com/api/v2/auth/token/get`

O access token expira em 4 horas. O refresh token é retornado na troca e deve ser mantido fora do código e do chat. A autorização da loja pode durar até 365 dias, conforme escolha do vendedor.

A implementação do projeto mantém a escrita bloqueada por padrão. Qualquer escrita futura exigirá `SHOPEE_OFFICIAL_SYNC_ENABLED=true` e `SHOPEE_WRITE_UNLOCK=I_UNDERSTAND_LIVE_SHOPEE_WRITES`.
