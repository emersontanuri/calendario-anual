# Calendário anual

Calendário pessoal self-hosted cuja peça principal é a **visualização anual
como uma grande tabela**: 12 meses em linhas, dias de 1 a 31 em colunas —
o ano inteiro numa tela só, no espírito do [anucal.com](https://anucal.com).

Um único container, um único processo Python (somente biblioteca padrão,
sem dependências) e um único arquivo **SQLite** como banco de dados.
O banco começa vazio; os eventos são os que você cadastrar.

## Recursos

- Tabela anual 12 × 31 no topo da página, com alternância entre
  **próximos 12 meses** e **ano civil** (com navegação de ano) e botão Hoje.
- Hoje destacado, fins de semana sombreados, dias inexistentes hachurados.
- No celular, cada mês quebra em duas meias-linhas (1–16 e 17–31),
  sem rolagem lateral.
- Eventos com título, início/fim (vários dias), categoria, cor, emoji,
  notas e recorrência simples (**mensal** no mesmo dia ou **anual** no
  mesmo dia/mês).
- Clique num dia para ver, adicionar, editar e excluir eventos;
  filtros por categoria.
- API JSON mínima servida pelo mesmo processo, com `/health`.
- Autenticação básica opcional por variáveis de ambiente.

## Como rodar (Docker Compose)

```bash
cp .env.example .env   # opcional: ajuste porta e autenticação
docker compose up -d
```

Abra <http://localhost:8080>. Para parar: `docker compose down`
(os dados ficam no volume `calendario-data`).

## Como rodar sem Docker

Requer apenas Python 3.10+:

```bash
python3 app.py
# ou: PORT=9000 DB_PATH=./meu-calendario.db python3 app.py
```

## Variáveis de ambiente

| Variável        | Padrão              | Descrição                                             |
| --------------- | ------------------- | ----------------------------------------------------- |
| `PORT`          | `8080`              | Porta HTTP (no Compose, a porta publicada no host)    |
| `HOST`          | `0.0.0.0`           | Endereço de escuta (uso sem Docker)                   |
| `DB_PATH`       | `./calendario.db`   | Arquivo SQLite (no Compose: `/data/calendario.db`)    |
| `AUTH_USER`     | _(vazio)_           | Usuário da autenticação básica                        |
| `AUTH_PASSWORD` | _(vazio)_           | Senha da autenticação básica                          |

A autenticação só liga quando `AUTH_USER` **e** `AUTH_PASSWORD` estão
definidas. Sem elas o calendário fica aberto — tudo bem para uso local,
mas **ative a autenticação (e use HTTPS no proxy/túnel) se for expor o
calendário à internet**, por exemplo via Cloudflare Tunnel. Nunca coloque
a senha no código nem no repositório: ela vive só no `.env`, que está no
`.gitignore`.

## Backup e restauração do SQLite

O banco é um arquivo só dentro do volume. Com o serviço no ar:

```bash
# Backup
docker compose cp calendario:/data/calendario.db ./calendario-backup.db

# Restauração (pare o serviço antes para não sobrescrever em uso)
docker compose down
docker compose run --rm --no-deps -v "$PWD:/backup" calendario \
  sh -c 'cp /backup/calendario-backup.db /data/calendario.db'  # ver nota abaixo
docker compose up -d
```

> Nota: a imagem é `python:slim` e roda como usuário não-root; se o `cp`
> acima falhar por permissão, restaure copiando o arquivo para o volume
> com um container temporário como root:
>
> ```bash
> docker run --rm -v calendario-anual_calendario-data:/data -v "$PWD:/backup" \
>   alpine cp /backup/calendario-backup.db /data/calendario.db
> ```
>
> (O nome do volume leva o prefixo do diretório do projeto; confira com
> `docker volume ls`.)

Sem Docker, backup é só copiar o arquivo apontado por `DB_PATH`.

## API

| Método | Rota                                   | Descrição                                  |
| ------ | -------------------------------------- | ------------------------------------------ |
| GET    | `/health`                              | `{"status": "ok"}` (sem autenticação)      |
| GET    | `/api/events?from=AAAA-MM-DD&to=AAAA-MM-DD` | Ocorrências no intervalo (recorrências expandidas) |
| GET    | `/api/events/{id}`                     | Evento original (a série, se recorrente)   |
| POST   | `/api/events`                          | Cria evento                                |
| PUT    | `/api/events/{id}`                     | Atualiza evento                            |
| DELETE | `/api/events/{id}`                     | Exclui evento                              |
| GET    | `/api/categories`                      | Categorias existentes                      |

Exemplo:

```bash
curl -X POST http://localhost:8080/api/events \
  -H 'Content-Type: application/json' \
  -d '{"title":"Exemplo","start_date":"2027-01-15","category":"pessoal",
       "color":"#16a34a","emoji":"📌","recurrence":"monthly"}'
```

Campos: `title` (obrigatório), `start_date` (obrigatório), `end_date`
(padrão: igual ao início), `category` (padrão: `geral`), `color`
(`#rrggbb`), `emoji`, `notes`, `recurrence` (`none` | `monthly` | `yearly`).

### Semântica da recorrência

- **Mensal**: mesmo dia do mês; meses sem esse dia são pulados
  (um evento no dia 31 não ocorre em fevereiro).
- **Anual**: mesmo dia/mês; 29/02 só ocorre em anos bissextos.
- A duração (`end_date - start_date`) se repete em cada ocorrência.
- Editar ou excluir um evento recorrente afeta a série inteira
  (não há exceções por ocorrência).

## Testes

```bash
python3 -m unittest discover -s tests -v
```

Os testes sobem o servidor numa porta livre com banco temporário e
exercitam CRUD, expansão de recorrência, validação, autenticação e
persistência após reiniciar o processo.

## Estrutura

```
app.py            servidor HTTP + API + SQLite (stdlib apenas)
static/index.html frontend (tabela anual)
Dockerfile
compose.yaml      um serviço, volume nomeado para o SQLite
tests/            testes de integração da API
```
