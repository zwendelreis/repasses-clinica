"""Confere filtros combinados, calendário e a exportação PDF com dados fictícios."""
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch
import runpy
import tkinter as tk

from pypdf import PdfReader


def verificar_linhas_pdf(módulo, filtros):
    nome_longo = 'NOME EXTENSO COM MUITAS LETRAS PARA CONFERIR QUEBRA DE LINHA NO PDF'
    dados = dict(data=filtros.início.isoformat(), medico=nome_longo, forma='Transferência bancária',
                 centavos=10000, situação=1, id='000000000001')
    resumo = ({dados['data']: 20000}, {'Transferência bancária': (2, 20000)}, {1: (2, 20000)})
    pdf = módulo['gerar_pdf_relatorio']('Promed Teste', filtros, resumo, 'Evolução no período',
                                       (dados, {**dados, 'medico': 'Outro Médico', 'id': '000000000002'}))
    detalhe = PdfReader(BytesIO(pdf)).pages[1]
    bases_texto, divisores = [], []
    for operandos, operador in detalhe.get_contents().operations:
        if operador == b'Tm' and float(operandos[5]) <= 476:
            bases_texto.append(float(operandos[5]))
        if operador == b'm' and float(operandos[0]) == 30:
            divisores.append(float(operandos[1]))
    assert len(divisores) == 2
    assert len(set(bases_texto)) >= 3
    for divisor in divisores:
        assert all(not -3 <= divisor - base <= 8 for base in bases_texto), (bases_texto, divisores)
    assert 'Outro Médico' in detalhe.extract_text()


def teste():
    módulo = runpy.run_path('RepassesClinica.pyw')
    pdf = Path('demonstracao/demonstrativo.pdf').read_bytes()
    hoje = date.today()
    início = hoje - timedelta(days=6)
    data_campo = módulo['data_campo']
    assert módulo['máscara_data']('02012026') == '02/01/2026'
    assert módulo['intervalo_datas']('29/02/2024', '29/02/2024') == (date(2024, 2, 29),) * 2
    for inválidas in [('29/02/2025', '30/03/2025'), ('31/12/2026', '01/12/2026')]:
        try:
            módulo['intervalo_datas'](*inválidas)
        except ValueError:
            pass
        else:
            raise AssertionError(f'Intervalo inválido aceito: {inválidas}')
    with TemporaryDirectory() as nome:
        pasta = Path(nome)
        repo = módulo['Repositorio'](pasta / 'repasses.sqlite3')
        raiz = tk.Tk()
        try:
            dados = dict(clinica='Promed Teste', cnpj='04.790.927/0001-23', medico='Dr. Lenilson',
                         cpf='123.456.789-09', periodo='Semana de teste', cidade='Guanambi - BA',
                         valor='125,50', forma='Pix')
            códigos = []
            for dia, forma, médico in [(início, 'Pix', 'Dr. Lenilson'), (hoje, 'Pix', 'Dr. Lenilson'),
                                      (hoje, 'Dinheiro', 'Dr. Lenilson'), (hoje, 'Pix', 'Dra. Maria'),
                                      (início - timedelta(days=1), 'Pix', 'Dr. Lenilson')]:
                códigos.append(repo.cadastrar({**dados, 'data': data_campo(dia), 'forma': forma, 'medico': médico}, pdf, None))
            for código in códigos[:4]:
                repo.registrar_envio(código)
            assinado = pasta / 'assinado.pdf'
            assinado.write_bytes(pdf)
            repo.anexar(códigos[1], 'assinado', assinado)
            app = módulo['Aplicativo'](raiz, repo)
            tela = módulo['RelatórioRepasses'](app, (início, hoje))
            tela.médico.set('LENILSON')
            tela.forma.set('Pix')
            tela.situação.set('Assinatura pendente')
            assert tela.aplicar()
            raiz.update()
            assert tela.total.cget('text') == 'R$ 125,50'
            assert [linha['id'] for linha in repo.linhas_relatorio(tela.filtros)] == códigos[:1]
            dias, formas, situações = tela.resumo
            assert dias == {início.isoformat(): 12550}
            assert formas == {'Pix': (1, 12550)}
            assert situações == {1: (1, 12550)}
            assert len(módulo['série_evolução'](tela.filtros, dias)[1]) == 7
            tela.modo.set('Por assinatura')
            tela.desenhar_gráfico()
            assert tela.gráfico.find_all()
            destino = pasta / 'relatorio.pdf'
            with patch('tkinter.filedialog.asksaveasfilename', return_value=str(destino)):
                tela.salvar_pdf()
            limite = monotonic() + 7
            while tela.andamento_pdf is not None and monotonic() < limite:
                raiz.update()
                sleep(.04)
            assert destino.is_file(), 'O relatório PDF não foi salvo.'
            páginas = PdfReader(str(destino)).pages
            assert len(páginas) == 2
            assert 'R$ 125,50' in páginas[0].extract_text()
            assert 'Assinatura pendente' in páginas[1].extract_text()
            assert códigos[0] in páginas[1].extract_text()
            assert códigos[1] not in páginas[1].extract_text()
            verificar_linhas_pdf(módulo, tela.filtros)
            tela.fechar()
            mês = date(2025, 12, 1)
            for médico, cpf, valor in (
                    ('Dra. Teste A', '123.456.789-09', '100,00'),
                    ('Dr. Teste B', '123.456.789-09', '200,00'),
                    ('dra. teste a', '12345678909', '300,00'),
                    ('Dra. Teste A', '123.456.789-00', '500,00')):
                repo.cadastrar({**dados, 'data': data_campo(mês), 'medico': médico, 'cpf': cpf,
                                'valor': valor}, pdf, None)
            mensal = módulo['ResumoMensal'](app, mês)
            raiz.update()
            assert mensal.total.cget('text') == 'R$ 1.100,00'
            itens = [tuple(map(str, mensal.médicos.item(item, 'values')))
                     for item in mensal.médicos.get_children()]
            assert itens == [
                ('Dra. Teste A', '1', 'R$ 500,00'),
                ('Dra. Teste A', '2', 'R$ 400,00'),
                ('Dr. Teste B', '1', 'R$ 200,00'),
            ], itens
            mensal.busca.set('TESTE B')
            mensal.listar_médicos()
            assert len(mensal.médicos.get_children()) == 1
            mensal.janela.destroy()
            app.consultar_datas()
            raiz.update()
            diálogo = next(filho for filho in raiz.winfo_children() if isinstance(filho, tk.Toplevel))
            popup = next(filho for filho in diálogo.winfo_children() if isinstance(filho, tk.Toplevel))
            assert popup.title() == 'Escolher data'
            popup.event_generate('<Escape>')
            raiz.update()
            diálogo.destroy()
        finally:
            for timer in raiz.tk.splitlist(raiz.tk.call('after', 'info')):
                raiz.after_cancel(timer)
            raiz.destroy()
            repo.db.close()


if __name__ == '__main__':
    teste()
    print('Filtros conjuntos, calendário, PDF e totais mensais por médico verificados.')
