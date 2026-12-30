"""Exercita duas réplicas e um servidor autenticado, sempre com dados sintéticos."""
from contextlib import ExitStack, closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
import runpy


def teste():
    módulo = runpy.run_path('RepassesClinica.pyw')
    dados = dict(clinica='Clínica Teste', cnpj='04.790.927/0001-23', medico='Médica Teste',
                 cpf='123.456.789-09', periodo='Repasse teste', cidade='Guanambi - BA',
                 valor='125,50', data=date.today().strftime('%d/%m/%Y'), forma='Pix', referencia_pix='')
    demonstrativo = Path('demonstracao/demonstrativo.pdf').read_bytes()
    pdf_exemplo = Path('demonstracao/recibo.pdf').read_bytes()
    with TemporaryDirectory() as nome, ExitStack() as recursos:
        pasta = Path(nome)
        casa = módulo['Repositorio'](pasta / 'Casa' / 'repasses.sqlite3')
        clínica = módulo['Repositorio'](pasta / 'Clínica' / 'repasses.sqlite3')
        for repo in (casa, clínica):
            recursos.callback(repo.db.close)
        primeiro = casa.cadastrar(dados, demonstrativo, None)
        for repo in (casa, clínica):
            módulo['preparar_réplica'](repo.db)
        chave = módulo['gerar_chave_sincronização']()

        def servidor(repo):
            serviço = módulo['iniciar_servidor_sincronização'](repo.caminho, chave, porta=0)
            recursos.callback(serviço.server_close)
            recursos.callback(serviço.shutdown)
            return f'http://127.0.0.1:{serviço.server_port}'

        endereço = servidor(casa)
        pedir = módulo['protocolo_sincronização'](endereço, chave)
        sincronizar = módulo['sincronizar_repasses']
        sem_chave = módulo['protocolo_sincronização'](endereço, módulo['gerar_chave_sincronização']())
        try:
            sem_chave('/estado')
        except HTTPError as erro:
            assert erro.code == 401
        else:
            raise AssertionError('Servidor aceitou chave inválida')

        sincronizar(casa.caminho, pedir)
        sincronizar(clínica.caminho, pedir)
        assert clínica.repasse(primeiro)['centavos'] == 12550

        segundo = clínica.cadastrar(dados, demonstrativo, None)
        arquivo = pasta / 'resposta.pdf'
        arquivo.write_bytes(demonstrativo)
        clínica.anexar(segundo, 'assinado', arquivo)
        assert casa.repasse(segundo) is None

        def conexão_caiu(rota, payload=None):
            resposta = pedir(rota, payload)
            if payload is not None:
                raise OSError('Simulação: confirmação perdida após gravar no servidor')
            return resposta

        try:
            sincronizar(clínica.caminho, conexão_caiu)
        except OSError:
            pass
        else:
            raise AssertionError('A conexão deveria falhar antes da confirmação')
        assert clínica.db.execute('SELECT operação FROM sync_pendente WHERE repasse=?', (segundo,)).fetchone()[0]
        sincronizar(clínica.caminho, pedir)
        sincronizar(casa.caminho, pedir)
        assert casa.documento(segundo, 'assinado')['conteudo'] == demonstrativo
        publicado = casa.db.execute('SELECT COUNT(*) FROM sync_publicado WHERE repasse=?', (segundo,)).fetchone()[0]
        aceito = casa.db.execute('SELECT COUNT(*) FROM sync_confirmado WHERE repasse=?', (segundo,)).fetchone()[0]
        assert publicado == aceito == 1

        casa.anexar(primeiro, 'assinado', arquivo)
        arquivo.write_bytes(pdf_exemplo)
        clínica.anexar(primeiro, 'assinado', arquivo)
        sincronizar(casa.caminho, pedir)
        resultado = sincronizar(clínica.caminho, pedir)
        assert resultado[2] == 1
        assert clínica.documento(primeiro, 'assinado')['conteudo'] == demonstrativo
        with closing(clínica.db.execute('SELECT conteúdo FROM sync_conflito WHERE repasse=?', (primeiro,))) as cursor:
            import json
            import zlib
            versão_local = json.loads(zlib.decompress(cursor.fetchone()[0]))
        _, documentos = módulo['validar_réplica'](primeiro, versão_local)
        assert any(item[1] == 'assinado' and item[-1] == pdf_exemplo for item in documentos)
        assert len(casa.listar()) == len(clínica.listar()) == 2

        outro = módulo['Repositorio'](pasta / 'Outro' / 'repasses.sqlite3')
        recursos.callback(outro.db.close)
        outro_endereço = servidor(outro)
        pedir_outro = módulo['protocolo_sincronização'](outro_endereço, chave)
        try:
            sincronizar(clínica.caminho, pedir_outro)
        except ValueError as erro:
            assert 'outro servidor' in str(erro)
        else:
            raise AssertionError('Réplica aceitou uma central diferente')
        assert outro.db.execute('SELECT COUNT(*) FROM sync_publicado').fetchone()[0] == 0


if __name__ == '__main__':
    teste()
    print('Migração, operação offline, autenticidade, reenvio sem duplicatas, conflitos e vínculo verificados.')
