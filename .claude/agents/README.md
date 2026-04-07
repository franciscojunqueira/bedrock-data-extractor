# Claude Code Agents

Subagentes deste projeto.

## azure-migration-executor

Executa o plano de migração AWS → Azure fase por fase.

**Invocação:**
```
Use o subagente azure-migration-executor para continuar a migração
```

Ou referenciando explicitamente em uma task:
```
Delegue ao azure-migration-executor a execução da próxima fase do plano
```

**Fonte da verdade:** [docs/AZURE_MIGRATION_PLAN.md](../../docs/AZURE_MIGRATION_PLAN.md)

**Checkpoints humanos obrigatórios:** Fases 1, 2, 11 + qualquer operação destrutiva.

**Rollback:** sempre disponível via `PROVIDER=aws`.
