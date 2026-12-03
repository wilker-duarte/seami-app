# 📄 08. Módulo VI: Gestão Contratual e Convênios

O **Módulo de Gestão Contratual** (`/gestao-contratual/`) centraliza o acompanhamento administrativo e financeiro dos contratos da creche, bem como a gestão institucional dos convênios com os órgãos parceiros (realocada da Central Administrativa).

* **Acesso**: Exclusivo para **Diretores** e **Master Admin**.

---

## 📑 1. Aba Contratos & Faturas (`/gestao-contratual/?tab=contratos`)

### 1.1. Cadastro e Controle de Contratos (`Contrato`)
Cada contrato registra:
* **Nº do Contrato** e **Nº Processo SEI**
* **Objeto do Contrato** e **Empresa / Fornecedor**
* **Valor Mensal (R$)** e **Valor Anual (R$)**: Com máscara monetária em tempo real com **separador de unidades de milhar** (ex.: `12.500,00` e `150.000,00`) e sugestão automática de Valor Anual (`Valor Mensal × 12`).
* **Número do Empenho**
* **Vigência** (`Início` e `Término`) e **Status** (`Vigente`, `Em Renovação`, `Suspenso`, `Encerrado`).
* **Múltiplos Anexos (`AnexoContrato`)**: Permite anexar múltiplos documentos (termo contratual, aditivos, nota de empenho, certidões em PDF/DOC/XLS/imagem) com visualização direta no card do contrato e gerenciamento no formulário de edição.

### 1.2. Controle Mensal de Faturas (`FaturaContrato`)
Dentro de cada contrato, o gestor pode lançar e acompanhar todas as faturas/notas fiscais:
* **Competência (Mês/Ano)**, **Nº da Fatura / NF**, **Valor (R$)** (com formatação de milhar) e **Nº do Empenho**.
* **Datas**: Emissão, Vencimento e Pagamento.
* **Situação com Alteração Rápida**: `Pendente / A Conferir`, `Atestada`, `Paga / Liquidada` e `Com Glosa / Divergência`.
* **Anexo da Nota Fiscal / Fatura**: Upload opcional em PDF ou imagem.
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
