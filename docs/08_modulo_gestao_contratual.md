# 📄 08. Módulo VI: Gestão Contratual e Convênios

O **Módulo de Gestão Contratual** (`/gestao-contratual/`) centraliza o acompanhamento administrativo e financeiro dos contratos da creche, bem como a gestão institucional dos convênios com os órgãos parceiros (realocada da Central Administrativa).

* **Acesso**: Exclusivo para **Master Admin**, **Diretor(a)** e **Auxiliares** (`@gestao_contratual_required` / `user.pode_acessar_gestao_contratual`). Demais perfis não visualizam o módulo no menu nem no Painel Geral e recebem `403 Forbidden` em acessos diretos.

---

## 📑 1. Aba Contratos & Faturas (`/gestao-contratual/?tab=contratos`)

### 1.1. Listagem Limpa, Filtro Anual / Período Personalizado e Páginas Dedicadas
Seguindo o mesmo padrão visual da aba de Convênios, a listagem principal exibe os indicadores e a tabela filtrados **por ano (padrão: ano atual)**, com seletor rápido de anos, **Período Personalizado (`De MM/AAAA` a `Até MM/AAAA`)** e opção **Toda a Vigência**:
* **Execução Financeira por Ano / Período**: Todos os cards (*Vigentes*, *Previsto*, *Já Pago*, *Falta p/ Finalizar* e *Alertas*), a barra de execução financeira e a contagem de meses refletem exclusivamente os meses vigentes dentro do ano ou período filtrado (ex.: um contrato de 15 meses exibe `5/12` no ano atual e `0/3` no ano seguinte), tanto na listagem quanto nos detalhes e no resumo do Painel Geral.
* **Página de Detalhes (`/gestao-contratual/contratos/<id>/`)**: Aberta ao clicar em **Ver** (preservando o filtro de período ativo), centraliza barra de filtro anual/personalizado, KPIs do período, alertas de pagamento, barra de progresso dinâmica multi-segmento (`Financeiro R$` / `Meses` com marcador de hoje), anexos e seções expansíveis de **Meses**, **Empenhos** e **Faturas**.
* **Página de Criação / Edição (`/gestao-contratual/contratos/novo/` e `/gestao-contratual/contratos/<id>/editar/`)**: Formulário dedicado em página própria para cadastro/edição de dados contratuais, valores mensal/anual com máscara monetária (`Valor Mensal × 12`), múltiplos empenhos e anexos.

### 1.2. Múltiplos Empenhos Dinâmicos e Cronograma de Meses (`EmpenhoContrato`)
* **Adição Múltipla e Puxada Automática do Processo**: Permite lançar vários empenhos de uma só vez (mensais ou anuais) puxando automaticamente o **Nº do Processo (SEI)** do contrato (editável), com sugestão de empenhos existentes ou criação de novos números.
* **Cálculo 100% Dinâmico (`Já Pago`, `Falta` e `Situação`)**: Na tabela de empenhos, as colunas **Já Pago**, **Falta** e **Situação** são recalculadas automaticamente conforme as faturas pagas vinculadas a cada empenho. O destaque de alerta (`🚨 Excedido`) aparece **exclusivamente em casos de excedência**, mantendo linha branca limpa para empenhos utilizados integralmente ou parcialmente (com suas respectivas badges verde/amarela). O sistema bloqueia a redução do valor de um empenho abaixo do montante já utilizado.
* **Meses do Contrato por Ano (até 10+ anos)**: Organiza todos os meses da vigência (suporte a contratos de até 10 anos / 132 meses) agrupados por **ano em seções recolhíveis** (expandindo automaticamente o ano atual e anos com alertas), com totais anuais, barra de progresso e atalhos para expandir/recolher todos os anos. Clicar em qualquer mês abre o formulário atualizado de **Fatura / NF** já preenchido com a competência e o saldo disponível do mês, exibindo as notas já registradas naquela competência (com atalho para edição) e acesso rápido para lançar empenho no mês.
* **Alertas de Pagamento**: Destaca contratos com mês atual ou anterior em aberto na listagem, nos detalhes do contrato e no resumo do **Painel Geral**.

### 1.3. Controle Mensal de Faturas (`FaturaContrato`), Rateio Multi-Empenho e Validações Automáticas
* **1 Nota Fiscal para 2 ou Mais Empenhos (`empenhos_vinculados`)**: Uma única fatura pode ser vinculada simultaneamente a vários empenhos (selecionando empenhos existentes com saldo disponível ou digitando novos números cadastrados automaticamente), contando com os atalhos **`🎯 Restante no último`** (preenche o último empenho com a diferença restante da nota) e **`⚖️ Dividir valor`**.
* **Processo Individual por Pagamento (`numero_processo`)**: Puxado automaticamente do processo SEI do contrato ao abrir a modal de fatura, podendo ser editado quando o pagamento tramitar em processo próprio.
* **Validações Financeiras Automáticas (Backend + Frontend)**:
  * **Teto Mensal por Competência**: Impede lançar ou liquidar notas que ultrapassem o valor mensal devido na competência (faturas glosadas não consomem o teto).
  * **Teto Global do Contrato**: Impede faturas ou soma de pagamentos superiores ao valor total do contrato.
  * **Saldo Disponível do Empenho**: Impede alocar em um empenho existente mais do que o saldo restante disponível, bem como somar rateios acima do valor total da nota.
* **Organização Anual Recolhível, Busca Rápida e Fechamento Manual (`✅ Encerrar Mês`)**: Cada ano da vigência do contrato possui sua própria seção recolhível em **Faturas / Notas Fiscais** (com resumo anual, barra de progresso, filtro por ano, busca instantânea por nº da nota, processo, empenho ou competência e atalho `+ Nota <Ano>`). Dentro de cada ano, notas da mesma competência são agrupadas e comparadas ao valor mensal devido, com o botão **`✅ Encerrar Mês`** no cabeçalho de cada competência (ao lado de `+ Completar` ou `✅ Limite do mês atingido`) para declarar o mês como concluído/pago (ex.: pagamentos com glosa ou desconto), removendo pendências/alertas e permitindo reabertura (`↺ Reabrir`) quando necessário.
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
