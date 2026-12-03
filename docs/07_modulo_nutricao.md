# 🍽️ 07. Módulo V: Nutrição e Controle Diário de Refeições

O **Módulo de Nutrição** (`/nutricao/`) permite às nutricionistas registrar diariamente a contagem de crianças atendidas em cada uma das **4 refeições** da creche, gerando automaticamente a planilha mensal consolidada para conferência com a Nota Fiscal enviada pela empresa fornecedora.

---

## 🥣 1. As 4 Refeições Controladas (`RegistroNutricao`)

Cada dia letivo possui lançamento numérico independente da quantidade de crianças por refeição:

| Refeição | Campo | Turno / Horário de Referência |
| :--- | :---: | :--- |
| **🍎 Colação** | `colacao` | Manhã |
| **🍽️ Almoço** | `almoco` | Meio-dia |
| **🥪 Lanche** | `lanche` | Tarde |
| **🍲 Jantar** | `jantar` | Fim de tarde |

* **Total Diário Automático (`total_dia`)**: Soma em tempo real das 4 refeições do dia.
* **Referência Informativa da Chamada**: Exibe opcionalmente a quantidade de crianças marcadas como presentes na chamada daquela data para apoio visual da nutricionista (sem restringir o preenchimento manual).

---

## 📅 2. Calendário Unificado com as Chamadas

O módulo utiliza exatamente o **mesmo calendário das chamadas** (`DiaNaoLetivo`):

* **🟢 Contagem Lançada**: Dias com registro salvo exibem indicador verde no calendário mensal.
* **🔵 Feriados e Recessos (`DiaNaoLetivo`)**: Dias classificados como indisponibilidade de funcionamento da creche exibem aviso em destaque e **não permitem lançamento de refeições** (ao cadastrar um feriado geral, qualquer lançamento naquela data é removido automaticamente).
* **Finais de Semana**: Diferenciados visualmente no calendário, com a planilha mensal focada nos dias úteis do mês.

---

## 🧾 3. Planilha Mensal e Conferência da Nota Fiscal

Ao final do mês (ou a qualquer momento), a tela apresenta:

1. **Cards Consolidados do Mês**: Total mensal e média diária de **Colação**, **Almoço**, **Lanche**, **Jantar** e o **Total Geral de Refeições (NF)**.
2. **Tabela Mensal Completa**: Lista todos os dias úteis do mês, sinaliza feriados/recessos e apresenta o rodapé **`TOTAL MENSAL (CONFERÊNCIA NOTA FISCAL)`**.
3. **Exportações Oficiais**:
   * **Planilha CSV/Excel (`/nutricao/exportar-csv/`)**: Arquivo UTF-8 com BOM pronto para abertura direta no Excel e conferência linha a linha com a Nota Fiscal.
   * **Relatório PDF (Conferência NF)**: Documento formatado em A4 com o quadro diário e totalizador mensal.
