"""Ponte do agente com o Corel: achar a peça no Corel a partir da caixa da análise."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zcfreader.agente_corel import calibrar_deslocamento, formas_da_regiao  # noqa: E402


def forma(id_, e, d, b, t, pais=()):
    return {"id": id_, "esquerda": e, "direita": d, "base": b, "topo": t, "pais": list(pais)}


def caixa(e, d, b, t):
    return {"esquerda": e, "direita": d, "base": b, "topo": t}


class TestPecaNoCorel(unittest.TestCase):
    def test_deslocamento_vem_das_pecas_de_mesma_medida(self):
        # Análise com origem no centro; no Corel a página começa no canto (+50, +30).
        formas = [forma("1", 40, 60, 20, 30), forma("2", 70, 80, 35, 40), forma("3", 0, 100, 0, 60)]
        caixas = [caixa(-10, 10, -10, 0), caixa(20, 30, 5, 10)]
        self.assertEqual(calibrar_deslocamento(formas, caixas, (100, 60)), (50, 30))

    def test_sem_medida_parecida_usa_o_centro_da_pagina(self):
        self.assertEqual(calibrar_deslocamento([forma("1", 0, 5, 0, 5)], [caixa(0, 20, 0, 20)], (100, 60)), (50, 30))

    def test_grupo_inteiro_na_regiao_seleciona_so_o_grupo(self):
        formas = [
            forma("g", 0, 10, 0, 10),
            forma("a", 0, 5, 0, 10, pais=["g"]),
            forma("b", 5, 10, 0, 10, pais=["g"]),
            forma("fora", 20, 30, 0, 10),
            forma("texto", 0, 10, 10.5, 12),
        ]
        pecas = formas_da_regiao(formas, caixa(-50, -40, -30, -20), (50, 30))
        self.assertEqual([f["id"] for f in pecas], ["g"])

    def test_parte_de_grupo_maior_seleciona_as_partes(self):
        # O grupo também tem o texto de fora: só as partes dentro da caixa entram.
        formas = [
            forma("g", 0, 10, 0, 12),
            forma("a", 0, 5, 0, 10, pais=["g"]),
            forma("b", 5, 10, 0, 10, pais=["g"]),
            forma("texto", 0, 10, 10.5, 12, pais=["g"]),
        ]
        self.assertEqual([f["id"] for f in formas_da_regiao(formas, caixa(0, 10, 0, 10), (0, 0))], ["a", "b"])


class TestDpi(unittest.TestCase):
    def test_dpi_pela_area_da_peca(self):
        from zcfreader.agente_corel import dpi_da_peca

        self.assertEqual(dpi_da_peca(100, 100), 300)   # 1 m²
        self.assertEqual(dpi_da_peca(50, 200), 300)
        self.assertEqual(dpi_da_peca(150, 100), 150)   # 1,5 m²
        self.assertEqual(dpi_da_peca(200, 100), 100)   # 2 m²
        self.assertEqual(dpi_da_peca(120, 200), 100)

    def test_grade_de_adesivos_sempre_300(self):
        from zcfreader.agente_corel import dpi_da_peca

        self.assertEqual(dpi_da_peca(100, 200, grade=True), 300)


class TestExportacoes(unittest.TestCase):
    @staticmethod
    def _banners(quantidade, caixa_do_item=None):
        # 4 banners de 120x200 lado a lado, numa candidata só.
        candidato = {"largura_cm": 120, "altura_cm": 200,
                     "caixa_cm": caixa(0, 510, 0, 200),
                     "posicoes_centro_cm": [{"x": 60 + 130 * n, "y": 100} for n in range(4)]}
        item = {"candidatos": ["A01"], "quantidade": {"valor": quantidade}}
        if caixa_do_item:
            item["caixa_cm"] = caixa_do_item
        return item, {"A01": candidato}

    def test_caixa_com_varias_copias_exporta_cada_copia(self):
        from zcfreader.agente_corel import exportacoes_do_item

        exportacoes, motivo = exportacoes_do_item(*self._banners(4))
        self.assertEqual(([e["quantidade"] for e in exportacoes], motivo), ([1, 1, 1, 1], ""))
        self.assertEqual({e["dpi"] for e in exportacoes}, {100})  # 120x200 = 2,4 m²

    def test_conta_que_nao_fecha_fica_para_o_operador(self):
        from zcfreader.agente_corel import exportacoes_do_item

        exportacoes, motivo = exportacoes_do_item(*self._banners(6))
        self.assertEqual(exportacoes, [])
        self.assertIn("conferir", motivo)

    def test_copias_da_mesma_arte_saem_num_jpg_so(self):
        # separar_ocorrencias já pôs a caixa de uma cópia: 1 JPG com a quantidade toda.
        from zcfreader.agente_corel import exportacoes_do_item

        exportacoes, _ = exportacoes_do_item(*self._banners(6, caixa(0, 120, 0, 200)))
        self.assertEqual([e["quantidade"] for e in exportacoes], [6])


class TestGrade(unittest.TestCase):
    @staticmethod
    def _passo(item, quantidade, largura, altura, material="Adesivo Leitoso Interm.", acabamento=""):
        return {"item": item, "quantidade": quantidade, "medida_cm": [largura, altura], "material": material,
                "acabamento": acabamento, "exportacoes": [{"quantidade": quantidade}]}

    def test_recorte_no_email_vale_para_os_adesivos(self):
        from zcfreader.agente_corel import aplicar_email, vai_para_grade

        passos = [self._passo(1, 100, 5, 5), self._passo(2, 1, 300, 100, material="Lona Brilho 440g")]
        aplicar_email(passos, "Bom dia, segue o pedido. Adesivos com recorte.")
        self.assertEqual([vai_para_grade(p) for p in passos], [True, False])
        self.assertTrue(passos[0]["recorte_do_email"])

    def test_sem_recorte_no_email_nao_muda_nada(self):
        from zcfreader.agente_corel import aplicar_email, vai_para_grade

        passos = [self._passo(1, 100, 5, 5)]
        aplicar_email(passos, "Segue o pedido")
        self.assertFalse(vai_para_grade(passos[0]))

    def test_fileiras_com_2mm_e_nova_grade_passando_de_150(self):
        from zcfreader.agente_corel import montar_grades

        # 10x10 em 102 cm: 10 por fileira (10*10 + 9*0,2 = 101,8).
        # 14 fileiras = 142,6 cm; a 15ª iria a 152,8 cm, então abre a 2ª grade.
        grades = montar_grades([{"id": "1.1", "largura": 10, "altura": 10, "quantidade": 160}], 102)
        self.assertEqual([len(g["posicoes"]) for g in grades], [140, 20])
        self.assertEqual(grades[0]["posicoes"][1]["x"], 10.2)
        self.assertEqual((grades[0]["largura_cm"], grades[0]["altura_cm"]), (101.8, 142.6))

    def test_peca_maior_que_a_bobina_nao_entra_na_grade(self):
        from zcfreader.agente_corel import montar_grades

        self.assertIsNone(montar_grades([{"id": "1.1", "largura": 400, "altura": 200, "quantidade": 1}], 102))

    def test_escolhe_a_bobina_com_menos_perda(self):
        from zcfreader.agente_corel import escolher_bobina

        # 120 cm de largura só cabe a partir da 1,27.
        self.assertEqual(escolher_bobina([{"id": "1.1", "largura": 120, "altura": 50, "quantidade": 2}])["bobina"],
                         "Adesivo 1,27")
        # Peças de 50 cm: 2 por fileira na 1,06 (sem perda de largura grande) é a melhor.
        self.assertEqual(escolher_bobina([{"id": "1.1", "largura": 50, "altura": 50, "quantidade": 4}])["bobina"],
                         "Adesivo 1,06")

    def test_mesmo_material_vai_numa_grade_so(self):
        from zcfreader.agente_corel import plano_de_grades

        passos = [self._passo(1, 100, 5, 5, acabamento="Recorte"), self._passo(2, 20, 3, 6, acabamento="Recorte"),
                  self._passo(3, 10, 5, 5, material="Adesivo Transparente", acabamento="Recorte"),
                  self._passo(4, 1, 100, 100)]
        grades = plano_de_grades(passos)
        self.assertEqual([(g["material"], g["itens"], g["dpi"]) for g in grades],
                         [("Adesivo Leitoso Interm.", [1, 2], 300), ("Adesivo Transparente", [3], 300)])
        self.assertEqual([p.get("grade") for p in passos], [1, 1, 2, None])


if __name__ == "__main__":
    unittest.main()
