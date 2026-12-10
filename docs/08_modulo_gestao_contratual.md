# 📄 08. Módulo VI: Gestão Contratual e Convênios

O **Módulo de Gestão Contratual** (`/gestao-contratual/`) centraliza o acompanhamento administrativo e financeiro dos contratos da creche, bem como a gestão institucional dos convênios com os órgãos parceiros (realocada da Central Administrativa).

* **Acesso**: Exclusivo para **Master Admin**, **Diretor(a)** e **Auxiliares** (`@gestao_contratual_required` / `user.pode_acessar_gestao_contratual`). Demais perfis não visualizam o módulo no menu nem no Painel Geral e recebem `403 Forbidden` em acessos diretos.

---

## 📑 1. Aba Contratos & Faturas (`/gestao-contratual/?tab=contratos`)

### 1.1. Listagem Limpa e Páginas Dedicadas
Seguindo o mesmo padrão visual da aba de Convênios, a listagem principal exibe apenas o essencial em tabela compacta (Contrato/Fornecedor, Vigência, Mensal/Anual, barra dinâmica de Execução Financeira, Situação do mês e ações **Ver**, **ZIP**, **Editar** e **Excluir**):
* **Página de Detalhes (`/gestao-contratual/contratos/<id>/`)**: Aberta ao clicar em **Ver**, centraliza KPIs do contrato, alertas de pagamento, barra de progresso dinâmica multi-segmento (`Financeiro R$` / `Meses` com marcador de hoje), anexos e seções expansíveis de **Meses**, **Empenhos** e **Faturas**.
* **Página de Criação / Edição (`/gestao-contratual/contratos/novo/` e `/gestao-contratual/contratos/<id>/editar/`)**: Formulário dedicado em página própria para cadastro/edição de dados contratuais, valores mensal/anual com máscara monetária (`Valor Mensal × 12`), múltiplos empenhos e anexos.

### 1.2. Múltiplos Empenhos e Cronograma até o Final do Contrato (`EmpenhoContrato`)
* **Adição Múltipla Simultânea**: Permite lançar vários empenhos de uma só vez (mensais ou anuais) para liquidar o valor de uma competência ou cobertura anual, com resumo em tempo real e botão para dividir o valor entre as linhas.
* **Cronograma Mensal Completo**: Lista todos os meses até o término da vigência, identificando claramente meses já pagos (antes, no mês atual ou antecipados depois do mês atual), meses em aberto e o saldo **Já Pago (quanto já foi)** vs **Falta para Finalizar**.
* **Alertas de Pagamento**: Destaca contratos com mês atual ou anterior em aberto na listagem, nos detalhes do contrato e no resumo do **Painel Geral**.

### 1.3. Controle Mensal de Faturas (`FaturaContrato`) e Anexos em ZIP (`AnexoContrato`)
* **Processo Individual por Pagamento (`numero_processo`)**: Cada fatura/pagamento possui seu próprio campo de Nº do Processo (SEI) dentro do mesmo contrato, exibido na tabela de faturas, no formulário de cadastro/edição e nas exportações.
* **Soma Automática por Mês**: Notas fiscais/faturas pertencentes à mesma competência são agrupadas e somadas automaticamente até completar o valor mensal do contrato, exibindo o percentual liquidado e eventual saldo faltante.
* **Situação com Alteração Rápida**: `Pendente / A Conferir`, `Atestada`, `Paga / Liquidada` e `Com Glosa / Divergência`.
* **Download de Todos os Anexos em ZIP (`/gestao-contratual/contratos/<id>/anexos/baixar-zip/`)**: Compacta em um único arquivo `.zip` todos os anexos diretos do contrato (`Anexos_Contrato/`) e todos os documentos/NFs das faturas vinculadas (`Faturas_NF/`), com tratamento automático de nomes duplicados.
* **Exportação**: Relatórios consolidados em **PDF** e **Planilha CSV**.

---

## 🏛️ 2. Aba Convênios & Órgãos (`/gestao-contratual/?tab=convenios`)

Realocada integralmente da Central Administrativa para a Gestão Contratual (acessos antigos a `/administracao/?tab=orgaos` redirecionam automaticamente para esta aba).

* **Classificação Institucional**: Diferenciação entre **🏛️ Órgão Central** (mantenedor da creche, ex.: MS — Ministério da Saúde) e **🤝 Órgãos Conveniados**.
* **Tabela Limpa e Objetiva**: Exibe `Órgão / Convênio`, `Sigla`, `Crianças Matriculadas`, `Pais Vinculados`, `Status` e `Ações`.
* **Visualização de Itens em Modal (`👁️ Ver`)**: Os itens em cumprimento de acordo (`ItemAcordoOrgao`) são exibidos exclusivamente dentro de um modal dedicado ao clicar em **Ver** na coluna **Ações** (com contador compacto `recebidos/total`), permitindo:
  * Alterar status (`⏳ Aguardando recebimento` ↔ `✅ Recebido`) em tempo real.
  * Informar ou editar o **Número de Patrimônio** opcional (`🏷️ + Nº Patrimônio`).
  * Abrir diretamente a edição/adição de novos itens do acordo.
* **Exportação**: Relatório Oficial em **PDF** e **Planilha CSV** contemplando órgãos, vínculos, itens de acordo e números de patrimônio.
