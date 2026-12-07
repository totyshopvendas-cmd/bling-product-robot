# Agente local do Banco de Imagens Bling

O robô na Railway cria uma exportação individual quando o produto termina o enriquecimento e o estoque. Este agente roda no Windows, baixa cada exportação concluída e extrai as imagens em:

```text
D:\Meu Drive\Jonh\BANCO DE IMAGENS BLING
```

## Primeira execução

Abra o PowerShell e execute:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\image-bank-agent.ps1
```

O agente pedirá a senha do **painel TotyShop**. Ele não pede nem armazena a senha do Bling. A sessão fica somente em memória durante a execução.

O agente mantém um histórico local em:

```text
%LOCALAPPDATA%\TotyShop\ImageBankAgent\downloaded.json
```

Assim, o mesmo arquivo não é baixado novamente.

## O que ele faz

- verifica a fila de produtos concluídos;
- baixa o ZIP individual de cada produto;
- extrai `BANCO_DE_IMAGENS_BLING`;
- atualiza `Produtos_Pai\SKU` ou `Produtos_Simples\SKU`;
- mantém o índice CSV e o arquivo de instruções.

Ele **não apaga imagens do Bling**. A exclusão continua sendo uma operação separada e protegida, porque a API do Bling não fornece uma exclusão confiável de anexos. Nenhuma imagem é apagada pelo agente local.
