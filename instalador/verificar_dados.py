"""Fixture sintética para conferir backup, atualização e recuperação no Windows."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import runpy
import sys


def recibo_teste():
    return {
        'clinica': 'Clínica Teste', 'cnpj': '04.790.927/0001-23',
        'medico': 'Profissional de Teste', 'cpf': '123.456.789-09',
        'periodo': '01/11/2020 a 15/11/2020', 'cidade': 'Guanambi - BA',
        'valor': '1.250,50', 'data': '15/11/2020', 'forma': 'Pix',
        'referencia_pix': 'FIXTURE-ATUALIZACAO',
    }


def preparar(app, banco, demonstrativo):
    repo = app['Repositorio'](banco)
    try:
        dados = recibo_teste()
        codigo = repo.cadastrar(dados, demonstrativo, demonstrativo)
        assinado = banco.parent / 'assinado-teste.pdf'
        assinado.write_bytes(demonstrativo)
        repo.anexar(codigo, 'assinado', assinado)
        assinado.unlink()
        repo.salvar_rascunho({'campos': dados, 'origem': 'teste.pdf', 'página': None,
                              'comprovante': None, 'etapa': 2}, (demonstrativo, None))
        repo.salvar_perfil({'clinica': dados['clinica']})
        extra = banco.parent / 'Cópia extra'
        extra.mkdir()
        app['CopiasAutomaticas'](banco).configurar(extra)
    finally:
        repo.db.close()


def conferir(app, banco, demonstrativo):
    repo = app['Repositorio'](banco)
    cópias = app['CopiasAutomaticas'](banco)
    try:
        registro, = repo.listar()
        codigo = registro['id']
        assert registro['medico'] == 'Profissional de Teste'
        assert registro['centavos'] == 125050
        assert registro['data'] == '2020-11-15'
        assert repo.rascunho()[1] == demonstrativo
        assert repo.perfil()['clinica'] == 'Clínica Teste'
        documentos = {tipo: repo.documento(codigo, tipo)['conteudo']
                      for tipo in ('demonstrativo', 'recibo', 'pix', 'assinado')}
        assert documentos['recibo'].startswith(b'%PDF-')
        assert all(documentos[tipo] == demonstrativo for tipo in ('demonstrativo', 'pix', 'assinado'))
        local = next(cópias.pasta.glob('repasses-auto-*.sqlite3'))
        extra = cópias.destino() / local.name
        assert local.read_bytes() == extra.read_bytes()
        with TemporaryDirectory() as temp:
            recuperado = app['Repositorio'](Path(temp) / 'recuperado.sqlite3')
            try:
                dados = recibo_teste()
                existente = recuperado.cadastrar({**dados, 'medico': 'Outro Profissional'}, demonstrativo, None)
                assert recuperado.resumir_cópia(extra) == (1, True)
                assert recuperado.recuperar_cópia(extra) == (1, 0, True)
                assert recuperado.recuperar_cópia(extra) == (0, 1, False)
                assert recuperado.repasse(existente)['medico'] == 'Outro Profissional'
                assert recuperado.perfil()['clinica'] == 'Clínica Teste'
                assert recuperado.rascunho()[1] == demonstrativo
                assert all(recuperado.documento(codigo, tipo)['conteudo'] == conteúdo
                           for tipo, conteúdo in documentos.items())
            finally:
                recuperado.db.close()
    finally:
        repo.db.close()
    print('Histórico, PDFs, rascunho, perfil e cópias local e extra verificados.')


if __name__ == '__main__':
    modo, código = sys.argv[1:]
    módulo = runpy.run_path(código)
    pasta = Path(os.environ['LOCALAPPDATA']) / 'RepassesClinica'
    pdf = Path('demonstracao/demonstrativo.pdf').read_bytes()
    operação = {'preparar': preparar, 'conferir': conferir}[modo]
    operação(módulo, pasta / 'repasses.sqlite3', pdf)
