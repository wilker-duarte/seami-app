# 📚 Documentação Oficial do Sistema SEAMI (v2.14)
## Acompanhamento e Gestão de Presença Infantil

Bem-vindo à documentação técnica e operacional do **SEAMI (Sistema Educacional de Acompanhamento e Monitoramento Infantil)**. Este repositório de documentos detalha todos os fluxos de trabalho, regras de negócio, permissões de acesso por perfil e a integração entre os módulos do sistema.

---

## 🗂️ Índice da Documentação

| Arquivo | Título & Tema | Descrição |
| :--- | :--- | :--- |
| **[01. Perfis e Permissões](01_perfis_e_permissoes.md)** | `01_perfis_e_permissoes.md` | Detalhamento dos 8 perfis (Superadmin/Master, Direção, Coordenação, Enfermagem, Nutricionista, Professores, Auxiliares e Estagiário), matriz de permissões e navegação. |
| **[02. Ciclo de Vida do Aluno](02_ciclo_de_vida_aluno.md)** | `02_ciclo_de_vida_aluno.md` | Da matrícula inicial, alocação em salas (Amizade, União, Felicidade, Carinho, Alegria), observabilidade de realocação de turma/turno, desligamento e reativação. |
| **[03. Módulo I: Controle de Frequência](03_modulo_frequencia_e_chamada.md)** | `03_modulo_frequencia_e_chamada.md` | Lançamento diário de chamada por turnos (Integral, Matutino, Vespertino), validação de status (P, F, FJ), consulta e relatórios analíticos. |
| **[04. Módulo II: Caderno de Registros](04_caderno_de_registros_seami.md)** | `04_caderno_de_registros_seami.md` | Registro de faltas e atestados médicos (com marcador *Caso de Saúde* e CID), controle de atrasos, saídas antecipadas, Espaço Materno e relatórios analíticos (Doenças/Contágio apenas para casos de saúde, Permanência por Órgão e Responsáveis exceto MS para 1º e 2º responsável). |
| **[05. Módulo III: Enfermagem](05_modulo_enfermaria.md)** | `05_modulo_enfermaria.md` | Atendimento clínico infantil (acessível a qualquer usuário autenticado com vínculo direto ao autor do registro), controle de saída imediata, afastamentos e automações de prontuário. |
| **[06. Módulo IV: Papelaria & Materiais](06_modulo_papelaria_e_materiais.md)** | `06_modulo_papelaria_e_materiais.md` | Gestão de estoque pedagógico, kits de materiais por sala, entregas individuais por aluno, auditoria de estoque e relatório oficial aos pais. |
| **[07. Módulo V: Nutrição](07_modulo_nutricao.md)** | `07_modulo_nutricao.md` | Contagem diária de crianças nas 4 refeições (Colação, Almoço, Lanche e Jantar), calendário integrado aos feriados das chamadas e planilha mensal para conferência da Nota Fiscal. |
| **[08. Módulo VI: Gestão Contratual](08_modulo_gestao_contratual.md)** | `08_modulo_gestao_contratual.md` | Contratos com páginas dedicadas, empenhos com saldos dinâmicos (Já Pago/Falta/Situação), 1 nota para múltiplos empenhos, validação automática de teto mensal/contrato/empenhos, modal de Meses do Contrato, download de anexos em ZIP e Convênios & Órgãos. |

---

## 🏛️ Arquitetura Geral e Visão dos Módulos

```mermaid
graph TD
    A[Portal SEAMI v2.14] --> B[Painel Geral / Dashboard Inteligente]
    
    B --> C[Módulo I: Controle de Frequência]
    B --> D[Módulo II: Caderno de Registros]
    B --> E[Módulo III: Enfermagem]
    B --> F[Módulo IV: Papelaria & Materiais]
    B --> N[Módulo V: Nutrição]
    B --> GC[Módulo VI: Gestão Contratual & Convênios]
    B --> G[Módulo de Administração & Usuários]

    C <-->|Sincronização Bidirecional| D
    C <-->|Calendário Unificado & Feriados| N
    E -->|Gera Saída / Afastamento Automático| D
    D -->|Reflete Justificativa na Chamada| C
    F -->|Entrega por Criança Matriculada| H[Cadastro de Alunos]
    GC -->|Convênios & Órgãos| H
    H --> C
    H --> D
    H --> E
```

---

## 🚀 Guia Rápido de Acesso às Rotas Principais

| Módulo / Funcionalidade | Rota URL | Perfil Mínimo |
| :--- | :--- | :--- |
| **Painel Geral (Dashboard)** | `/dashboard/` | Qualquer autenticado |
| **Portal de Consulta Externa (Dashboard Público)** | `/consulta/` | Público (Read-Only, espelho do Painel Geral) |
| **Lançar Chamada Diária** | `/presencas/chamada/` | Professor / Admin |
| **Consulta & Relatórios de Chamada** | `/presencas/chamada/consulta/` | Professor (suas salas) / Admin (todas) |
| **Alunos & Matrículas** | `/presencas/alunos/` | Professor (suas salas) / Admin (todas) |
| **Caderno de Registros (Atrasos, Faltas, Atestados)** | `/caderno/` | Qualquer autenticado |
| **Módulo de Enfermagem** | `/enfermaria/` | Qualquer autenticado |
| **Estoque de Papelaria** | `/papelaria/estoque/` | Qualquer autenticado |
| **Entregas de Material por Aluno** | `/papelaria/entregas/` | Qualquer autenticado |
| **Lista de Material para os Pais** | `/papelaria/relatorio-pais/` | Qualquer autenticado |
| **Módulo V: Nutrição (Refeições e Conferência NF)** | `/nutricao/` | Qualquer autenticado |
| **Módulo VI: Gestão Contratual (Contratos, Empenhos, Faturas e Convênios)** | `/gestao-contratual/` | Auxiliar / Diretor / Master Admin |
| **Gestão de Usuários & Convites** | `/accounts/usuarios/` | Diretor / Master Admin |
| **Central Administrativa (Feriados, Turmas e Parâmetros)** | `/administracao/` | Diretor / Master Admin |
| **Central de Exportação Geral** | `/exportacao/` | Diretor / Master Admin |
