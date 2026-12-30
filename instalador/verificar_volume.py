"""Confere histórico, totais e restauração com uma base grande de dados sintéticos."""
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import runpy
import sqlite3
import tkinter as tk
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter


def pdf_teste(nome, tamanho):
    escritor = PdfWriter(clone_from=PdfReader(str(Path('demonstracao') / nome)))
    escritor.add_metadata({'/Fixture': 'd' * tamanho})
    arquivo = BytesIO()
    escritor.write(arquivo)
    return arquivo.getvalue()


def popular(repo, início, total, hoje, arquivos):
    sql = """INSERT INTO repasse
        (id, clinica, cnpj, medico, cpf, periodo, centavos, data, cidade, referencia_pix, criado, enviado, forma)
        VALUES (?, 'Clínica Teste', '04.790.927/0001-23', ?, ?, 'Janeiro a dezembro', ?, ?, 'Guanambi - BA',
                '', ?, ?, ?)"""
    with repo.db:
        repo.db.executemany(sql, (
            (f'{i:012d}', f'Médico {i % 263:03d}', f'{i % 263:011d}', 10100 + i,
             (hoje - timedelta(days=i % 331)).isoformat(),
             (hoje - timedelta(days=330 - i // 500)).isoformat() + 'T12:00:00',
             hoje.isoformat() + 'T09:00' if i % 3 else None,
             ('Pix', 'Dinheiro', 'Transferência bancária')[i % 3])
            for i in range(início, total)
        ))
        repo.db.executemany('INSERT INTO documento VALUES (?,?,?,?)', (
            (f'{i:012d}', tipo, nome, conteúdo)
            for i in range(início, total)
            for tipo, nome, conteúdo in arquivos
            if tipo != 'assinado' or i % 5 == 0
        ))


def medir(ação):
    início = perf_counter()
    retorno = ação()
    return retorno, round((perf_counter() - início) * 1000, 1)


def conferir_histórico(módulo, repo, total):
    raiz = tk.Tk()
    try:
        def abrir():
            classe = módulo['Aplicativo']
            with patch.object(classe, 'acompanhar_backup', return_value=None):
                interface = classe(raiz, repo)
            raiz.update()
            return interface

        app, abertura = medir(abrir)
        _, histórico = medir(app.mostrar_histórico)
        assert len(app.lista.get_children()) == 100
        assert app.última_página == (total - 1) // 100
        _, última = medir(lambda: app.navegar_histórico(app.última_página))
        assert '000000000000' in app.lista.get_children()
        (resultados, contagens, encontrados, _, _), busca = medir(
            lambda: repo.consultar_histórico(None, 'Todas as situações', 'MÉDICO 007', 0))
        assert encontrados == len(range(7, total, 263))
        assert resultados and all(r['medico'] == 'Médico 007' for r in resultados)
        assert sum(contagens) == total
        app.filtro.set(módulo['SITUACOES'][1])
        assert all(app.lista.item(i, 'values')[-1] == 'Pendente' for i in app.lista.get_children())
        assert app.pendência_detalhe.cget('text').startswith('Enviado em')
        resumo, gráfico = medir(lambda: módulo['ResumoMensal'](app, date.today().replace(day=1)))
        raiz.update()
        assert resumo.total.cget('text') == módulo['brl'](resumo.série[-1][1])
        assert len(resumo.formas.get_children()) == 3
        resumo.janela.destroy()
        assert max(abertura, histórico, última, busca, gráfico) < 8000
        print(f'{total} recibos | abertura {abertura} ms | histórico {histórico} ms | '
              f'última página {última} ms | busca {busca} ms | resumo {gráfico} ms', flush=True)
    finally:
        for timer in raiz.tk.splitlist(raiz.tk.call('after', 'info')):
            raiz.after_cancel(timer)
        raiz.destroy()


def conferir_documentos(módulo, repo, total, pasta, arquivos):
    caminho, tempo = medir(lambda: módulo['CopiasAutomaticas'](repo.caminho).criar_local()[1])
    consulta = sqlite3.connect(caminho.as_uri() + '?mode=ro', uri=True)
    try:
        assert consulta.execute('SELECT COUNT(*) FROM repasse').fetchone()[0] == total
        for tipo, _, conteúdo in arquivos:
            assert consulta.execute(
                'SELECT conteudo FROM documento WHERE repasse=? AND tipo=?', ('000000000000', tipo)
            ).fetchone()[0] == conteúdo
    finally:
        consulta.close()
    with repo.db:
        repo.db.execute("UPDATE repasse SET medico='Dra. Áurea / Sousa?' WHERE id='000000000000'")
    primeiro = repo.exportar_envio('000000000000', pasta)
    segundo = repo.exportar_envio('000000000000', pasta)
    assert primeiro != segundo
    assert primeiro.name.startswith(f'Dra. Áurea Sousa - {date.today().isoformat()}')
    assert {arquivo.name for arquivo in primeiro.iterdir()} == {
        'mensagem.txt', 'demonstrativo.pdf', 'recibo-para-assinar.pdf'}
    assert (segundo / 'demonstrativo.pdf').read_bytes() == arquivos[0][2]
    print(f'Backup de {caminho.stat().st_size / 1024**2:.1f} MiB em {tempo} ms; PDFs e exportação conferidos.')


if __name__ == '__main__':
    módulo = runpy.run_path('RepassesClinica.pyw')
    arquivos = (
        ('demonstrativo', 'demonstrativo.pdf', pdf_teste('demonstrativo.pdf', 6000)),
        ('recibo', 'recibo-para-assinar.pdf', pdf_teste('recibo.pdf', 4600)),
        ('assinado', 'recibo-assinado.pdf', pdf_teste('recibo.pdf', 6100)),
    )
    with TemporaryDirectory(prefix='repasses-volume-') as teste:
        pasta = Path(teste).resolve()
        caminho = pasta / 'repasses.sqlite3'
        total_anterior = 0
        for total in (1000, 2000, 50000):
            repo = módulo['Repositorio'](caminho)
            try:
                popular(repo, total_anterior, total, date.today(), arquivos)
            finally:
                repo.db.close()
            repo = módulo['Repositorio'](caminho)
            try:
                conferir_histórico(módulo, repo, total)
                if total == 50000:
                    conferir_documentos(módulo, repo, total, pasta, arquivos)
            finally:
                repo.db.close()
            total_anterior = total
