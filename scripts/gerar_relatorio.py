#!/usr/bin/env python3
"""Gera o relatório dos testes de escalabilidade a partir do CSV (somente biblioteca padrão).

Entrada : docs/resultados_escalabilidade.csv (uma linha por execução de medir_escalabilidade)
Saída   : docs/RESULTADOS_ESCALABILIDADE.md + gráficos SVG em docs/

Repetições da mesma combinação (solicitações x workers) são resumidas pela média.
"""
import argparse
import csv
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean

CORES = {1: "#2563eb", 2: "#16a34a", 3: "#ea580c", 4: "#9333ea", 5: "#0891b2"}


def ler(caminho):
    linhas = []
    with open(caminho, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if not r.get("workers_pagamento"):
                continue  # sem número de workers não dá para comparar cenários
            linhas.append(r)
    return linhas


def num(valor):
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def agrupar(linhas):
    grupos = defaultdict(list)
    for r in linhas:
        grupos[(int(r["solicitacoes"]), int(r["workers_pagamento"]))].append(r)
    resumo = {}
    for chave, rs in grupos.items():
        def media(col):
            vals = [num(r[col]) for r in rs if num(r[col]) is not None]
            return mean(vals) if vals else None
        resumo[chave] = {
            "n": len(rs),
            "t_pag": media("tempo_ultimo_pagamento_s"),
            "t_total": media("tempo_total_s"),
            "vazao": media("throughput_compras_min"),
            "pico_pag": media("pico_pagamentos_ready"),
            "pico_ing": media("pico_ingressos_ready"),
            "pico_not": media("pico_notificacoes_ready"),
            "criadas": media("criadas"),
            "seg_pag": rs[-1]["seg_pagamento"],
            "seg_ing": rs[-1]["seg_ingressos"],
            "seg_not": rs[-1]["seg_notificacao"],
            "recusa": rs[-1]["taxa_recusa"],
            "integridade": all(r["integridade_ok"] == "True" for r in rs),
            "erros": sum(int(float(r["erros"])) for r in rs),
        }
    return resumo


def fmt(v, casas=1):
    return "–" if v is None else f"{v:.{casas}f}"


def segundos(txt):
    """'7' -> 7.0 ; '5-10' -> 7.5 (média da faixa)."""
    partes = [float(x) for x in str(txt).split("-")]
    return sum(partes) / len(partes)


# ---------------------------------------------------------------- gráficos SVG
def grafico_barras(titulo, rotulo_y, categorias, series, caminho, unidade=""):
    """series: {rotulo_da_serie: {categoria: valor|None}} -> barras agrupadas em SVG."""
    largura, altura = 760, 380
    ml, mr, mt, mb = 70, 20, 50, 70
    maximo = max((v for s in series.values() for v in s.values() if v is not None), default=1) or 1
    passo = 10 ** math.floor(math.log10(maximo))
    topo = math.ceil(maximo / passo) * passo
    if topo / passo < 3:
        passo /= 2
        topo = math.ceil(maximo / passo) * passo
    area_w, area_h = largura - ml - mr, altura - mt - mb
    grupo_w = area_w / len(categorias)
    barra_w = min(46, grupo_w * 0.8 / max(1, len(series)))

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {largura} {altura}" '
        f'width="{largura}" height="{altura}" font-family="sans-serif" font-size="12">',
        f'<rect width="{largura}" height="{altura}" fill="#ffffff"/>',
        f'<text x="{largura / 2}" y="26" text-anchor="middle" font-size="16" font-weight="bold">{titulo}</text>',
    ]
    y = 0.0
    while y <= topo + 1e-9:
        py = mt + area_h - (y / topo) * area_h
        out.append(f'<line x1="{ml}" y1="{py:.1f}" x2="{largura - mr}" y2="{py:.1f}" stroke="#e5e7eb"/>')
        out.append(f'<text x="{ml - 8}" y="{py + 4:.1f}" text-anchor="end" fill="#4b5563">{y:g}</text>')
        y += passo
    out.append(f'<text x="16" y="{mt + area_h / 2}" transform="rotate(-90 16 {mt + area_h / 2})" '
               f'text-anchor="middle" fill="#4b5563">{rotulo_y}</text>')

    for i, cat in enumerate(categorias):
        gx = ml + i * grupo_w + grupo_w / 2
        inicio = gx - barra_w * len(series) / 2
        for j, (nome, dados) in enumerate(series.items()):
            v = dados.get(cat)
            if v is None:
                continue
            h = (v / topo) * area_h
            x = inicio + j * barra_w
            cor = CORES.get(j + 1, "#6b7280")
            out.append(f'<rect x="{x:.1f}" y="{mt + area_h - h:.1f}" width="{barra_w - 3:.1f}" '
                       f'height="{h:.1f}" fill="{cor}"/>')
            out.append(f'<text x="{x + (barra_w - 3) / 2:.1f}" y="{mt + area_h - h - 4:.1f}" '
                       f'text-anchor="middle" font-size="11">{v:.0f}{unidade}</text>')
        out.append(f'<text x="{gx:.1f}" y="{mt + area_h + 20}" text-anchor="middle">{cat} solicitações</text>')

    lx = ml
    for j, nome in enumerate(series):
        cor = CORES.get(j + 1, "#6b7280")
        out.append(f'<rect x="{lx}" y="{altura - 24}" width="12" height="12" fill="{cor}"/>')
        out.append(f'<text x="{lx + 18}" y="{altura - 14}">{nome}</text>')
        lx += 18 + 8 * len(nome) + 24
    out.append("</svg>")
    Path(caminho).write_text("\n".join(out), encoding="utf-8")


# ---------------------------------------------------------------- relatório
def gerar(entrada, saida_md):
    pasta = Path(saida_md).parent
    linhas = ler(entrada)
    if not linhas:
        raise SystemExit(f"Nenhuma medição utilizável em {entrada}.")
    resumo = agrupar(linhas)
    tamanhos = sorted({n for n, _ in resumo})
    workers = sorted({w for _, w in resumo})
    ref = resumo[next(iter(resumo))]

    def serie(campo):
        return {f"{w} worker(s)": {n: resumo.get((n, w), {}).get(campo) for n in tamanhos} for w in workers}

    grafico_barras("Tempo até o último pagamento", "segundos", tamanhos, serie("t_pag"),
                   pasta / "grafico_tempo_pagamentos.svg", "s")
    grafico_barras("Tempo até finalizar todas as compras", "segundos", tamanhos, serie("t_total"),
                   pasta / "grafico_tempo_total.svg", "s")
    grafico_barras("Pico de mensagens aguardando na fila 'pagamentos'", "mensagens", tamanhos,
                   serie("pico_pag"), pasta / "grafico_pico_fila_pagamentos.svg")

    seg_pag = segundos(ref["seg_pag"])
    md = [
        "# Resultados dos testes de escalabilidade",
        "",
        "> Gerado por `scripts/gerar_relatorio.py` a partir de `docs/resultados_escalabilidade.csv`. "
        "Não edite à mão: rode `./scripts/escalabilidade.sh` e o relatório é refeito.",
        "",
        "## Condições do teste",
        "",
        f"- Tempo simulado: pagamento = {ref['seg_pag']} s, ingressos = {ref['seg_ing']} s, "
        f"notificação = {ref['seg_not']} s",
        f"- Pagamentos recusados: {ref['recusa']}% (distribuídos de forma determinística)",
        "- Concorrência por worker: 1 (`WORKER_CONCURRENCY=1`), prefetch 1, uma fila vazia antes de cada execução",
        "- Mesma quantidade de tarefas em cada cenário; só o número de workers de pagamento muda",
        f"- Repetições por combinação: {', '.join(str(resumo[k]['n']) for k in sorted(resumo))} "
        "(quando há mais de uma, os valores são a média)",
        "",
        "## Tempo até o último pagamento (s)",
        "",
        "Etapa diretamente afetada pelo número de workers de pagamento. "
        "“Ideal” = ⌈solicitações ÷ workers⌉ × tempo do pagamento (sem nenhuma sobrecarga).",
        "",
        "| Solicitações | " + " | ".join(f"{w} worker(s)" for w in workers) + " | "
        + " | ".join(f"Ideal {w}" for w in workers) + " |",
        "|---|" + "---|" * (2 * len(workers)),
    ]
    for n in tamanhos:
        reais = [fmt(resumo.get((n, w), {}).get("t_pag")) for w in workers]
        ideais = [fmt(math.ceil(n / w) * seg_pag) for w in workers]
        md.append(f"| {n} | " + " | ".join(reais) + " | " + " | ".join(ideais) + " |")

    md += ["", "![Tempo até o último pagamento](grafico_tempo_pagamentos.svg)", "",
           "## Ganho (speedup) e eficiência no pagamento", "",
           "Speedup = tempo com 1 worker ÷ tempo com N workers. Eficiência = speedup ÷ N.", "",
           "| Solicitações | " + " | ".join(f"{w} worker(s)" for w in workers) + " |",
           "|---|" + "---|" * len(workers)]
    for n in tamanhos:
        base = resumo.get((n, 1), {}).get("t_pag") if (n, 1) in resumo else None
        celulas = []
        for w in workers:
            t = resumo.get((n, w), {}).get("t_pag")
            if base and t:
                sp = base / t
                celulas.append(f"{sp:.2f}x ({sp / w * 100:.0f}%)")
            else:
                celulas.append("–")
        md.append(f"| {n} | " + " | ".join(celulas) + " |")

    md += ["", "## Tempo até finalizar todas as compras (s)", "",
           "| Solicitações | " + " | ".join(f"{w} worker(s)" for w in workers) + " |",
           "|---|" + "---|" * len(workers)]
    for n in tamanhos:
        md.append(f"| {n} | " + " | ".join(fmt(resumo.get((n, w), {}).get("t_total")) for w in workers) + " |")
    md += ["", "![Tempo total](grafico_tempo_total.svg)", "",
           "## Vazão (compras finalizadas por minuto)", "",
           "| Solicitações | " + " | ".join(f"{w} worker(s)" for w in workers) + " |",
           "|---|" + "---|" * len(workers)]
    for n in tamanhos:
        md.append(f"| {n} | " + " | ".join(fmt(resumo.get((n, w), {}).get("vazao")) for w in workers) + " |")

    md += ["", "## Acúmulo de mensagens nas filas (pico de mensagens *ready*)", "",
           "Amostrado a cada 0,5 s na API do RabbitMQ Management.", "",
           "| Solicitações | Workers | pagamentos | ingressos | notificacoes |", "|---|---|---|---|---|"]
    for n in tamanhos:
        for w in workers:
            r = resumo.get((n, w))
            if r:
                md.append(f"| {n} | {w} | {fmt(r['pico_pag'], 0)} | {fmt(r['pico_ing'], 0)} | {fmt(r['pico_not'], 0)} |")
    md += ["", "![Pico da fila de pagamentos](grafico_pico_fila_pagamentos.svg)", "",
           "## Integridade", ""]
    todas_ok = all(r["integridade"] for r in resumo.values())
    md.append("Todas as execuções passaram na verificação de integridade (estoque, sem duplicidades)."
              if todas_ok else "**Atenção:** alguma execução falhou na verificação de integridade.")
    erros = sum(r["erros"] for r in resumo.values())
    md.append(f"\nCompras terminadas em ERRO nas medições: {erros}.")
    Path(saida_md).write_text("\n".join(md) + "\n", encoding="utf-8")
    return saida_md


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--entrada", default="docs/resultados_escalabilidade.csv")
    ap.add_argument("--saida", default="docs/RESULTADOS_ESCALABILIDADE.md")
    a = ap.parse_args()
    print("Relatório gerado em", gerar(a.entrada, a.saida))
