# Banco de imagens JonhDrop

Este utilitário é separado do robô de cadastro e não altera o Bling. Ele faz login no JonhDrop, abre o fluxo de publicação do catálogo, percorre todas as páginas encontradas e baixa as imagens para uma pasta organizada por SKU.

Por padrão, ele baixa **todo o catálogo JonhDrop**. Na execução aparece um campo para informar um SKU. Se o campo ficar vazio, todo o catálogo é processado. Se um SKU for informado, somente esse produto é gravado no banco.

## Pasta do banco

O destino padrão é:

```text
D:\JonhDrop Imaggens\robo-jonhdrop\Imagens Jonh\SKU
```

Cada SKU recebe uma subpasta. O robô remove imagens repetidas dentro do mesmo SKU pelo hash do conteúdo e cria um relatório `.json` e `.csv` na pasta raiz.

## Primeira instalação no Windows

Abra o PowerShell na pasta deste robô e execute:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install playwright
python -m playwright install chromium
```

Se o PowerShell bloquear a ativação, execute somente nesta janela:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

## Execução normal

Use primeiro o modo visível. O robô solicitará o usuário e a senha do JonhDrop. Os dados ficam somente na memória durante a execução.

```powershell
.\.venv\Scripts\Activate.ps1
python .\johndrop_image_bank.py
```

Quando aparecer:

```text
SKU específico (pressione Enter para baixar todo o catálogo):
```

- deixe vazio e pressione Enter para baixar todo o catálogo;
- informe, por exemplo, `ABC-123` para baixar somente esse SKU.

Também é possível passar o SKU diretamente:

```powershell
python .\johndrop_image_bank.py --sku ABC-123
```

Para testar a navegação com dois produtos sem gravar imagens:

```powershell
python .\johndrop_image_bank.py --max-products 2 --dry-run
```

## Regras do robô

- Não cadastra produtos no JonhDrop.
- Não chama a API de escrita do Bling.
- Não consulta a Bling e não depende dela para escolher o catálogo.
- Não apaga imagens do JonhDrop nem da Bling.
- Baixa as imagens do catálogo JonhDrop e evita duplicidade dentro de cada SKU.
- Coleta somente as imagens que aparecem depois do título `IMAGES` no formulário do produto, abaixo de `Custo de Compra`.
- Não percorre o restante da página para escolher imagens.
- Compara o hash das imagens já existentes na pasta do SKU e registra `já existia` sem criar cópia.
- Registra produtos sem SKU, falhas e timeouts no relatório.

Em cada execução o robô revisa as páginas do catálogo desde a primeira. Isso atualiza a lista quando existem mais páginas ou novos produtos. Os itens já concluídos são pulados.

O site pode mudar os textos ou seletores da tela. Quando isso ocorrer, o relatório indicará o item que falhou sem apagar arquivos já gravados.

## Se o robô parar

O progresso fica salvo em `progresso_johndrop.json` dentro da pasta `Imagens Jonh`. Abra novamente `INICIAR_BANCO_IMAGENS.bat` e responda `S` para continuar. O robô pula os itens já concluídos.

Para começar novamente desde a primeira página, dê dois cliques em `REINICIAR_CATALOGO.bat`.
