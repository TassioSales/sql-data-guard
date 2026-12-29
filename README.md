# sql-data-guard

Motor declarativo de **Qualidade de Dados, Contratos de Schema e Auditoria Star Schema** em **Python + DuckDB**, pronto para rodar em pipelines ETL/ELT e CI/CD.

```mermaid
flowchart LR
    A["CSV / Parquet / JSON"] --> B["DuckDB In-Memory Engine"]
    C["contract.yaml"] --> B
    B --> D["Schema & RegEx & Range"]
    B --> E["Star Schema FK Audit"]
    B --> F["IQR Outliers & Lei de Benford"]
    D & E & F --> G["Relatório Markdown / JSON + Exit Code CI"]
```

## Recursos

- **Contratos declarativos em YAML:** zero código repetitivo para validar entregas de dados.
- **Integridade Star Schema:** valida chaves órfãs entre tabelas fato e dimensão diretamente via `LEFT JOIN` em DuckDB.
- **Validações de domínio e estatística:** `not_null`, `unique`, `range`, `regex` (ex.: CPF/CNPJ), `iqr_outliers` e `benford` (Desvio Médio Absoluto da Lei de Benford).
- **Severidade configurável:** regras `error` bloqueiam o pipeline (`exit 1`); regras `warning` alertam sem quebrar o job.
- **Proteção contra SQL Injection:** validação estrita de identificadores e queries parametrizadas.

## Instalação e Uso

```bash
pip install -e ".[dev]"
sql-data-guard examples/contract.yaml
sql-data-guard examples/contract.yaml --format json
```

## Exemplo de Contrato (`examples/contract.yaml`)

```yaml
name: vendas_star_schema
tables:
  - name: dim_clientes
    source: dim_clientes.csv
    required_columns: [cliente_id, nome, cpf]
    checks:
      - type: unique
        column: cliente_id
      - type: regex
        column: cpf
        pattern: '^\d{3}\.\d{3}\.\d{3}-\d{2}$'
relationships:
  - fact_table: fato_vendas
    fact_column: cliente_id
    dim_table: dim_clientes
    dim_column: cliente_id
```

## Testes e Lint

```bash
ruff check src tests
pytest -v
```

## Licença

MIT — Tássio Sales
