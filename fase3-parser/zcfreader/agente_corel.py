"""Ponte do agente com o CorelDRAW: analisa um pedido e exporta os itens (simulação).

Fluxo de um pedido:
1. Analisa o CDR com as regras (sem IA), como a macro do Leitor.
2. Copia o CDR para uma pasta de trabalho e abre a CÓPIA no Corel do operador
   (a exportação mexe no desenho: guias e texto de identificação).
3. Para cada item: seleciona a peça no Corel e chama o Portal Tools
   (``mod200_InterpretadorProducao.PonteTraduzir`` e ``PonteSimular``), que gera o
   nome oficial e exporta o JPG em Documentos\\PortalTools\\simulacao. Nada vai para
   o Portal Flow.
4. Grava ``relatorio.json`` na pasta de trabalho com o que foi feito em cada item.

Uso:
    python -m zcfreader.agente_corel pedido.cdr --so-plano   # só analisa, não usa o Corel
    python -m zcfreader.agente_corel pedido.cdr              # analisa e exporta no Corel
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

from .ponte_corel import _analisar_regras, _caixa_do_item, caixas_das_copias, finalizar_resultado

PASTA_TRABALHO = Path(os.environ.get("USERPROFILE", ".")) / "Documents" / "LeitorPedidosCDR" / "agente"
PROJETO_GMS = "GlobalMacros"
MODULO = "mod200_InterpretadorProducao"
CDR_CENTIMETRO = 4  # cdrCentimeter
TOLERANCIA_REGIAO_CM = 0.3
BORDA_LONA_MM = 50.0


# ----------------------------------------------------------------------------------------
# Análise (sem Corel)
# ----------------------------------------------------------------------------------------

def analisar(cdr: Path) -> tuple[dict, dict]:
    """Resultado das regras (já com nomes do Portal Flow) e as candidatas do arquivo."""
    # O Corel aberto nunca é usado pela análise: o desenho vem do próprio arquivo.
    import zcfreader.visao_api as visao_api
    visao_api.renderizar_com_corel = lambda *a, **k: None
    from .agente import extrair_fatos

    fatos = extrair_fatos(cdr)
    resultado = _analisar_regras(cdr, fatos)
    finalizar_resultado(resultado, fatos)
    return resultado, fatos.get("candidatos") or {}


def dpi_da_peca(largura_cm: float, altura_cm: float, grade: bool = False) -> int:
    """Regra da gráfica (17/11/2026): grade de adesivos sempre 300; senão, pela área.

    Até 1 m² (100x100) = 300; de 1 a 2 m² = 150; 2 m² ou mais (200x100) = 100.
    A grade vai em 300 seja qual for o tamanho: os adesivos dentro dela são pequenos.
    """
    if grade:
        return 300
    area_m2 = largura_cm * altura_cm / 10_000
    if area_m2 <= 1 + 1e-6:
        return 300
    if area_m2 < 2 - 1e-6:
        return 150
    return 100


def _area(caixa: dict) -> float:
    return max(caixa["direita"] - caixa["esquerda"], 0) * max(caixa["topo"] - caixa["base"], 0)


def exportacoes_do_item(item: dict, candidatos: dict) -> tuple[list[dict], str]:
    """Cada JPG a exportar ({caixa_cm, quantidade}) e, se não der, o motivo.

    - Uma peça (ou grade, ou cópias da mesma arte já reduzidas a uma): 1 JPG com a quantidade.
    - Caixa cobrindo várias cópias (4 banners de 120x200 lado a lado): 1 JPG por cópia,
      com a quantidade dividida entre elas; se a conta não fecha, o operador confere.
    """
    caixa = _caixa_do_item(item, candidatos)
    quantidade = int((item.get("quantidade") or {}).get("valor") or 1)
    if not caixa:
        return [], "item sem peça desenhada (só escrito no pedido)"
    copias = caixas_das_copias(item, candidatos)
    def com_dpi(c: dict, n: int) -> dict:
        largura, altura = c["direita"] - c["esquerda"], c["topo"] - c["base"]
        return {"caixa_cm": c, "quantidade": n, "dpi": dpi_da_peca(largura, altura, bool(item.get("grade")))}

    if len(copias) < 2 or _area(caixa) < 1.5 * _area(copias[0]):
        return [com_dpi(caixa, quantidade)], ""
    if quantidade % len(copias):
        return [], f"{quantidade} unidades em {len(copias)} peças: conferir quanto vai de cada"
    return [com_dpi(c, quantidade // len(copias)) for c in copias], ""


def plano(resultado: dict, candidatos: dict) -> list[dict]:
    """O que exportar: um registro por item, com a caixa da peça (cm da análise)."""
    passos = []
    for n, item in enumerate(resultado.get("itens") or [], 1):
        dimensoes = item.get("dimensoes") or {}
        exportacoes, motivo = exportacoes_do_item(item, candidatos)
        passos.append({
            "item": n,
            "quantidade": (item.get("quantidade") or {}).get("valor"),
            "medida_cm": [round((dimensoes.get("largura_mm") or 0) / 10, 2),
                          round((dimensoes.get("altura_mm") or 0) / 10, 2)],
            "material": (item.get("material") or {}).get("valor"),
            "acabamento": (item.get("acabamento") or {}).get("valor") or "",
            "situacao": item.get("situacao") or "",
            "caixa_cm": _caixa_do_item(item, candidatos),
            "exportacoes": exportacoes,
            "motivo_sem_exportar": motivo,
        })
    return passos


# ----------------------------------------------------------------------------------------
# Texto do e-mail e grade de adesivos recortados (regras de 17-18/11/2026)
# ----------------------------------------------------------------------------------------

# (nome no Portal Tools, largura da bobina, largura útil para montar a grade), em cm.
BOBINAS_ADESIVO = [("Adesivo 1,06", 106, 102), ("Adesivo 1,27", 127, 122), ("Adesivo 1,52", 152, 148)]
ESPACO_GRADE_CM = 0.2          # o Duplicar do Portal Tools sempre deixa 2 mm
ALTURA_MAXIMA_GRADE_CM = 150   # passando disso, abre outra grade


def texto_do_email(cdr: Path, arquivo: Path | None = None) -> str:
    """Assunto e corpo do e-mail do pedido. Por enquanto vem de um .txt ao lado do CDR
    (``<nome do cdr>.txt`` ou ``email.txt``); depois virá direto do Gmail."""
    candidatos = [arquivo] if arquivo else [cdr.with_suffix(".txt"), cdr.parent / "email.txt"]
    for caminho in candidatos:
        if caminho and caminho.is_file():
            return caminho.read_text(encoding="utf-8", errors="replace")
    return ""


def aplicar_email(passos: list[dict], texto: str) -> None:
    """O e-mail vale como texto do pedido: "recorte" escrito lá vale para os adesivos
    (ex.: peônias, onde o recorte só estava no e-mail)."""
    if not re.search(r"(?i)recort", texto or ""):
        return
    for passo in passos:
        if _e_adesivo(passo) and "recort" not in passo["acabamento"].casefold():
            passo["acabamento"] = " + ".join(filter(None, [passo["acabamento"], "Recorte"]))
            passo["recorte_do_email"] = True


def _e_adesivo(passo: dict) -> bool:
    return (passo.get("material") or "").casefold().startswith("adesivo")


def vai_para_grade(passo: dict) -> bool:
    return _e_adesivo(passo) and "recort" in (passo.get("acabamento") or "").casefold()


def montar_grades(pecas: list[dict], largura_util: float) -> list[dict] | None:
    """Monta as cópias em fileiras como o Duplicar: da esquerda para a direita, 2 mm entre
    as peças; fileira cheia desce; grade passando de ~150 cm de altura abre outra.

    ``pecas``: [{"largura", "altura", "quantidade", "id"}]. Devolve as grades com a posição
    de cada cópia (cm, a partir do canto de cima à esquerda), ou None se alguma peça não
    cabe na largura (essa vai para o Fatiar, não para a grade).
    """
    copias = [(p["largura"], p["altura"], p["id"]) for p in pecas for _ in range(int(p["quantidade"]))]
    copias.sort(key=lambda c: (-c[1], -c[0]))  # mais altas primeiro: fileiras mais cheias
    grades: list[dict] = []
    grade = None
    x = y = altura_fileira = 0.0
    for largura, altura, id_ in copias:
        if largura > largura_util + 1e-6:
            return None
        if x and x + largura > largura_util + 1e-6:
            y, x, altura_fileira = y + altura_fileira + ESPACO_GRADE_CM, 0.0, 0.0
        if grade is None or (x == 0 and y and y + altura > ALTURA_MAXIMA_GRADE_CM + 1e-6):
            grade = {"largura_cm": 0.0, "altura_cm": 0.0, "posicoes": []}
            grades.append(grade)
            x = y = altura_fileira = 0.0
        grade["posicoes"].append({"id": id_, "x": round(x, 2), "y": round(y, 2)})
        x += largura + ESPACO_GRADE_CM
        altura_fileira = max(altura_fileira, altura)
        grade["largura_cm"] = round(max(grade["largura_cm"], x - ESPACO_GRADE_CM), 2)
        grade["altura_cm"] = round(max(grade["altura_cm"], y + altura_fileira), 2)
    return grades


def escolher_bobina(pecas: list[dict]) -> dict | None:
    """A bobina com menos perda de material (largura da bobina x altura das grades, menos
    a área das peças). Empate fica com a mais estreita."""
    area_pecas = sum(p["largura"] * p["altura"] * int(p["quantidade"]) for p in pecas)
    melhor = None
    for nome, largura_bobina, largura_util in BOBINAS_ADESIVO:
        grades = montar_grades(pecas, largura_util)
        if not grades:
            continue
        perda = sum(largura_bobina * g["altura_cm"] for g in grades) - area_pecas
        if melhor is None or perda < melhor["perda_cm2"] - 1e-6:
            melhor = {"bobina": nome, "largura_util_cm": largura_util, "grades": grades,
                      "perda_cm2": round(perda, 1)}
    return melhor


def plano_de_grades(passos: list[dict]) -> list[dict]:
    """Junta os adesivos com recorte do mesmo material numa grade (ou mais, pela altura).

    Cada arte é uma exportação do item (o item 6 das peônias tem 4 artes de 5x7, 5 de
    cada); o id "item.arte" diz qual arte duplicar no Corel.
    """
    por_material: dict[str, list[dict]] = {}
    for passo in passos:
        if not vai_para_grade(passo):
            continue
        largura, altura = passo["medida_cm"]
        exportacoes = passo["exportacoes"] or [{"quantidade": passo["quantidade"] or 1}]
        for n, exportacao in enumerate(exportacoes, 1):
            por_material.setdefault(passo["material"], []).append(
                {"id": f'{passo["item"]}.{n}', "largura": largura, "altura": altura,
                 "quantidade": exportacao["quantidade"]})
    grades = []
    for material, pecas in por_material.items():
        escolha = escolher_bobina(pecas)
        if not escolha:
            continue  # peça maior que a bobina: fica no fluxo normal (Fatiar)
        itens = sorted({int(p["id"].split(".")[0]) for p in pecas})
        for passo in passos:
            if passo["item"] in itens:
                passo["grade"] = len(grades) + 1
        grades.append({"numero": len(grades) + 1, "material": material, "itens": itens,
                       "dpi": dpi_da_peca(0, 0, grade=True), **escolha})
    return grades


# ----------------------------------------------------------------------------------------
# Peças no Corel (lógica pura, testável sem o Corel)
# ----------------------------------------------------------------------------------------

def calibrar_deslocamento(formas: list[dict], caixas: list[dict], pagina_cm: tuple[float, float]) -> tuple[float, float]:
    """Deslocamento entre as coordenadas da análise (origem no centro da página) e as do Corel.

    Igual ao ``CalibrarDeslocamento`` da macro: cada forma do Corel com a medida de uma
    peça da análise vota num deslocamento; vence o mais votado. Sem votos, usa o centro
    da página.
    """
    votos: dict[tuple[float, float], list] = {}
    for caixa in caixas:
        largura, altura = caixa["direita"] - caixa["esquerda"], caixa["topo"] - caixa["base"]
        for forma in formas:
            if (abs((forma["direita"] - forma["esquerda"]) - largura) < 0.15
                    and abs((forma["topo"] - forma["base"]) - altura) < 0.15):
                dx, dy = forma["esquerda"] - caixa["esquerda"], forma["base"] - caixa["base"]
                votos.setdefault((round(dx, 1), round(dy, 1)), []).append((dx, dy))
    if not votos:
        return pagina_cm[0] / 2, pagina_cm[1] / 2
    return max(votos.values(), key=len)[0]


def formas_da_regiao(formas: list[dict], caixa: dict, deslocamento: tuple[float, float]) -> list[dict]:
    """Formas inteiras dentro da caixa; se o grupo inteiro está dentro, fica só o grupo.

    Igual ao ``SelecionarRegiao`` da macro. Cada forma: id, esquerda, direita, base,
    topo e ``pais`` (ids dos grupos acima dela, do mais próximo ao mais distante).
    """
    dx, dy = deslocamento
    e, d = caixa["esquerda"] + dx - TOLERANCIA_REGIAO_CM, caixa["direita"] + dx + TOLERANCIA_REGIAO_CM
    b, t = caixa["base"] + dy - TOLERANCIA_REGIAO_CM, caixa["topo"] + dy + TOLERANCIA_REGIAO_CM
    dentro = {f["id"] for f in formas
              if f["esquerda"] >= e and f["direita"] <= d and f["base"] >= b and f["topo"] <= t}
    return [f for f in formas if f["id"] in dentro and not any(p in dentro for p in f.get("pais") or [])]


# ----------------------------------------------------------------------------------------
# Corel (automação COM)
# ----------------------------------------------------------------------------------------

class Corel:
    """O CorelDRAW já aberto pelo operador. Só trabalha na cópia do pedido."""

    def __init__(self):
        import win32com.client

        # O Corel não se registra como "programa ativo" (GetActiveObject falha), mas o
        # Dispatch se liga ao Corel já aberto. Fechado, ele abriria um: o agente não quer isso.
        import subprocess

        lista = subprocess.run(["tasklist", "/FI", "IMAGENAME eq CorelDRW.exe"], capture_output=True, text=True,
                               errors="replace").stdout
        if "CorelDRW.exe" not in lista:
            raise RuntimeError("Abra o CorelDRAW antes de rodar o agente.")
        self.app = win32com.client.dynamic.Dispatch("CorelDRAW.Application")
        self.doc = None
        self._formas: dict[str, object] = {}

    def abrir(self, cdr: Path):
        self.doc = self.app.OpenDocument(str(cdr))
        self.doc.Activate()
        return self.doc

    def formas(self) -> list[dict]:
        """Caixa (cm) de todos os objetos da página, inclusive dentro de grupos."""
        unidade = self.doc.Unit
        self.doc.Unit = CDR_CENTIMETRO
        try:
            todas = self.doc.ActivePage.Shapes.FindShapes()
            lista = []
            self._formas = {}
            for i in range(1, todas.Count + 1):
                forma = todas.Item(i)
                chave = str(forma.StaticID)
                self._formas[chave] = forma
                pais, pai = [], self._pai(forma)
                while pai is not None and len(pais) < 50:
                    pais.append(str(pai.StaticID))
                    pai = self._pai(pai)
                lista.append({"id": chave, "esquerda": forma.LeftX, "direita": forma.RightX,
                              "base": forma.BottomY, "topo": forma.TopY, "pais": pais})
            return lista
        finally:
            self.doc.Unit = unidade

    @staticmethod
    def _pai(forma):
        try:
            pai = forma.ParentGroup
            return pai if pai is not None and pai.StaticID else None
        except Exception:
            return None

    def tamanho_pagina_cm(self) -> tuple[float, float]:
        unidade = self.doc.Unit
        self.doc.Unit = CDR_CENTIMETRO
        try:
            return self.doc.ActivePage.SizeWidth, self.doc.ActivePage.SizeHeight
        finally:
            self.doc.Unit = unidade

    def selecionar(self, ids: list[str]) -> int:
        faixa = self.app.CreateShapeRange()
        for chave in ids:
            faixa.Add(self._formas[chave])
        self.doc.ClearSelection()
        if faixa.Count:
            faixa.CreateSelection()
            try:
                self.app.ActiveWindow.ActiveView.ToFitShapeRange(faixa)
            except Exception:
                pass
        return faixa.Count

    def macro(self, nome: str, *argumentos) -> list[str]:
        """Roda uma função do mod200 e devolve a resposta separada por TAB."""
        resposta_arquivo = Path(os.environ.get("TEMP", ".")) / "ponte_agente_resposta.txt"
        resposta_arquivo.unlink(missing_ok=True)
        self.doc.Activate()
        resposta = self.app.GMSManager.RunMacro(PROJETO_GMS, f"{MODULO}.{nome}", *argumentos)
        if not resposta and resposta_arquivo.exists():
            resposta = resposta_arquivo.read_text(encoding="cp1252", errors="replace").rstrip("\r\n")
        if not resposta:
            return ["ERRO", f"O Corel não respondeu a {nome}. O mod200 com as funções Ponte está instalado?"]
        return str(resposta).split("\t")


# ----------------------------------------------------------------------------------------
# Pedido inteiro
# ----------------------------------------------------------------------------------------

def preparar_pasta(cdr: Path, base: Path = PASTA_TRABALHO) -> tuple[Path, Path]:
    pasta = base / f"{datetime.now():%Y%m%d-%H%M%S}-{cdr.stem[:60]}"
    pasta.mkdir(parents=True, exist_ok=True)
    copia = pasta / cdr.name
    shutil.copy2(cdr, copia)
    return pasta, copia


def exportar_pedido(cdr: Path, so_plano: bool = False, base: Path = PASTA_TRABALHO,
                    email: Path | None = None, real: bool = False, cliente_id: int | None = None,
                    apelido: str = "", origem: dict | None = None, ao_mudar=None) -> dict:
    """Modo real (26/11/2026, autorizado pelo Pedro): cria o pedido pelo Portal Tools (PonteCriarPedido:
    salva a CÓPIA do arquivo do cliente como "<código> - <cliente>.cdr" na pasta do dia) e exporta cada item
    pela exportação oficial (PonteExportar: JPG na pré-impressão + item previsto). O arquivo do cliente nunca
    é alterado. Quem confere é o operador: errado, apaga o JPG e exporta à mão.
    ``origem``: de onde veio o arquivo (conversa/mensagem do WhatsApp), gravado no relatório para medir depois."""
    avisar = ao_mudar or (lambda *a, **k: None)
    if real and not cliente_id:
        raise ValueError("modo real precisa do cliente do Portal Flow (cliente_id)")
    pasta, copia = preparar_pasta(cdr, base)
    avisar("analisando", "Analisando o arquivo…")
    resultado, candidatos = analisar(copia)
    passos = plano(resultado, candidatos)
    texto_email = texto_do_email(cdr, email)
    aplicar_email(passos, texto_email)
    grades = plano_de_grades(passos)
    relatorio = {"arquivo": str(cdr), "copia": str(copia), "inicio": datetime.now().isoformat(timespec="seconds"),
                 "modo": "so_plano" if so_plano else "real" if real else "simulacao", "email": texto_email,
                 "itens": passos, "grades": grades, "origem": origem or {}, "cliente_id": cliente_id, "pedido": None}
    (pasta / "analise.json").write_text(json.dumps(resultado, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    try:
        if not so_plano:
            avisar("abrindo", "Abrindo a cópia no Corel…")
            corel = Corel()
            corel.abrir(copia)
            formas = corel.formas()
            caixas = [p["caixa_cm"] for p in passos if p["caixa_cm"]]
            deslocamento = calibrar_deslocamento(formas, caixas, corel.tamanho_pagina_cm())
            if real:
                avisar("pedido", "Criando o pedido no Portal Tools…")
                r = corel.macro("PonteCriarPedido", str(int(cliente_id)), apelido or "")
                if r[0] != "OK":
                    raise RuntimeError(f"o Portal Tools não criou o pedido: {r[1] if len(r) > 1 else r}")
                r += [""] * (4 - len(r))
                relatorio["pedido"] = {"codigo": r[1], "cdr": r[2], "aviso": r[3]}
            for n, passo in enumerate(passos, 1):
                avisar("exportando", f"Exportando item {n} de {len(passos)}…")
                _exportar_item(corel, formas, deslocamento, passo, real=real)
    finally:
        relatorio["fim"] = datetime.now().isoformat(timespec="seconds")
        (pasta / "relatorio.json").write_text(json.dumps(relatorio, ensure_ascii=False, indent=2), encoding="utf-8")
        relatorio["pasta"] = str(pasta)
    return relatorio


def _exportar_item(corel: Corel, formas: list[dict], deslocamento: tuple[float, float], passo: dict,
                   real: bool = False) -> None:
    if passo.get("grade"):
        # Não exporta peça por peça: vai montado na grade (montagem no Corel é a próxima etapa).
        passo.update(estado="grade", motivo=f'vai na grade {passo["grade"]} (montagem no Corel ainda não feita)')
        return
    if not passo["exportacoes"]:
        passo.update(estado="conferir", motivo=passo["motivo_sem_exportar"])
        return
    if not passo.get("material"):
        # Sem material o Portal Tools recusa: melhor dizer o porquê do que mostrar o erro da tradução.
        passo.update(estado="conferir", motivo="o arquivo não diz o material: exportar à mão")
        return
    traducao = corel.macro("PonteTraduzir", passo["material"] or "", passo["acabamento"])
    traducao += [""] * (5 - len(traducao))
    passo["portal"] = {"produto": traducao[1], "tipo": traducao[2], "acabamentos": traducao[3],
                       "validacao": traducao[4]}
    if traducao[0] != "OK":
        passo.update(estado="erro", motivo=traducao[4] or traducao[1])
        return
    arquivos, erros = [], []
    for exportacao in passo["exportacoes"]:
        pecas = formas_da_regiao(formas, exportacao["caixa_cm"], deslocamento)
        if not pecas or corel.selecionar([f["id"] for f in pecas]) == 0:
            erros.append("não achei a peça no Corel")
            continue
        resposta = corel.macro("PonteExportar" if real else "PonteSimular", traducao[1], traducao[2],
                               exportacao["quantidade"], traducao[3], BORDA_LONA_MM, exportacao["dpi"])
        if resposta[0] == "OK":
            exportacao["arquivo"] = resposta[1] if len(resposta) > 1 else ""
            exportacao["cor"] = resposta[3] if len(resposta) > 3 else ""
            arquivos.append(f'{exportacao["arquivo"]} ({exportacao["dpi"]} dpi, {exportacao["cor"] or "?"})')
        else:
            erros.append(resposta[1] if len(resposta) > 1 else "sem resposta")
    passo.update(estado="exportado" if not erros else "erro", arquivo=" ; ".join(arquivos),
                 motivo=" ; ".join(erros))


def main(argumentos: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Analisa um pedido CDR e exporta os itens no Corel (simulação).")
    parser.add_argument("cdr", type=Path)
    parser.add_argument("--so-plano", action="store_true", help="só analisa e mostra o plano; não usa o Corel")
    parser.add_argument("--email", type=Path, help="texto do e-mail (.txt); sem isso, procura <nome do cdr>.txt "
                                                   "ou email.txt na pasta do CDR")
    parser.add_argument("--real", action="store_true", help="cria o pedido e exporta de verdade pelo Portal Tools")
    parser.add_argument("--cliente-id", type=int, help="id do cliente no Portal Flow (obrigatório com --real)")
    parser.add_argument("--apelido", default="", help="apelido do cliente (o Portal Flow confirma)")
    parser.add_argument("--origem", default="", help="JSON com a origem do arquivo (chat_id, msg_id)")
    parser.add_argument("--estado", type=Path, help="arquivo JSON de andamento (o painel mostra)")
    args = parser.parse_args(argumentos)

    def ao_mudar(etapa, mensagem, **extra):
        if args.estado:
            dados = {"etapa": etapa, "mensagem": mensagem, "atualizado_em": datetime.now().timestamp(), **extra}
            tmp = args.estado.with_suffix(".tmp")
            tmp.write_text(json.dumps(dados, ensure_ascii=False, default=str), encoding="utf-8")
            os.replace(tmp, args.estado)

    try:
        relatorio = exportar_pedido(args.cdr, so_plano=args.so_plano, email=args.email, real=args.real,
                                    cliente_id=args.cliente_id, apelido=args.apelido,
                                    origem=json.loads(args.origem) if args.origem else None, ao_mudar=ao_mudar)
    except Exception as e:  # noqa: BLE001 — a janela precisa ver o motivo
        ao_mudar("erro", str(e))
        raise
    ao_mudar("ok", "Pronto", relatorio=relatorio)
    if relatorio["email"]:
        print("Texto do e-mail lido junto com o pedido.\n")
    for passo in relatorio["itens"]:
        largura, altura = passo["medida_cm"]
        linha = f'{passo["item"]:>2}. {passo["quantidade"]} x {largura:g} x {altura:g} cm  {passo["material"]}'
        if passo["acabamento"]:
            linha += f' + {passo["acabamento"]}'
            if passo.get("recorte_do_email"):
                linha += " (recorte do e-mail)"
        if passo.get("grade") and not passo.get("estado"):
            linha += f'  -> grade {passo["grade"]}'
        elif passo.get("estado"):
            linha += f'  -> {passo["estado"]}: {passo.get("arquivo") or passo.get("motivo") or ""}'
        elif passo["exportacoes"]:
            quantidades = [str(e["quantidade"]) for e in passo["exportacoes"]]
            dpis = sorted({e["dpi"] for e in passo["exportacoes"]})
            linha += f'  -> {len(quantidades)} JPG ({" + ".join(quantidades)} un, {"/".join(map(str, dpis))} dpi)'
        else:
            linha += f'  -> conferir: {passo["motivo_sem_exportar"]}'
        print(linha)
    for grade in relatorio["grades"]:
        partes = [f'{g["largura_cm"]:g} x {g["altura_cm"]:g} cm ({len(g["posicoes"])} peças)' for g in grade["grades"]]
        print(f'\nGrade {grade["numero"]} — {grade["material"]} + Recorte, {grade["dpi"]} dpi, bobina '
              f'{grade["bobina"]} (perda {grade["perda_cm2"] / 10_000:.2f} m²): ' + " ; ".join(partes))
    print(f'\nPasta do pedido: {relatorio["pasta"]}')
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
