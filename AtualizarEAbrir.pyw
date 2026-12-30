"""Inicializador local e atualização do aplicativo a partir dos Releases."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile
import json
import os
import re
import runpy
import subprocess
import sys

PASTA = Path(__file__).resolve().parent
APP = 'RepassesClinica.pyw'
BASE = (PASTA / 'VERSION').read_text(encoding='ascii').strip()
REPO = 'zwendelreis/repasses-clinica'
API = f'https://api.github.com/repos/{REPO}/releases'
DADOS = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share') / 'RepassesClinica'
VERSOES = DADOS / 'versoes'
ATUALIZACAO = 'repasses-atualizacao.zip'
LIMITE = 2 * 1024 * 1024
HOSTS = {'api.github.com', 'github.com', 'release-assets.githubusercontent.com',
         'objects.githubusercontent.com'}


def versão(valor):
    if not isinstance(valor, str) or not re.fullmatch(r'v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}', valor):
        raise ValueError('Versão inválida.')
    return tuple(map(int, valor[1:].split('.')))


class RedirecionamentoGitHub(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != 'https' or url.netloc not in HOSTS:
            raise ValueError('Redirecionamento inesperado.')
        próxima = super().redirect_request(req, fp, code, msg, headers, newurl)
        if próxima and url.netloc != 'api.github.com':
            próxima.remove_header('Authorization')
        return próxima


def obter(url, aceita, token=None):
    cabeçalhos = {'Accept': aceita, 'User-Agent': 'RepassesClinica'}
    pedido = Request(url, headers=cabeçalhos)
    if token:
        if urlsplit(url).netloc != 'api.github.com':
            raise ValueError('Destino inválido para a credencial.')
        pedido.add_unredirected_header('Authorization', 'Bearer ' + token)
    with build_opener(RedirecionamentoGitHub()).open(pedido, timeout=12) as resposta:
        resultado = resposta.read(LIMITE + 1)
    if len(resultado) > LIMITE:
        raise ValueError('Pacote acima do limite.')
    return resultado


def versoes_locais():
    fontes = [(versão(BASE), BASE, PASTA / APP)]
    if VERSOES.is_dir():
        for arquivo in VERSOES.glob('v*.pyw'):
            try:
                fontes.append((versão(arquivo.stem), arquivo.stem, arquivo))
            except ValueError:
                continue
    return sorted(fontes, reverse=True)


def instalar_versão():
    token = os.environ.get('REPASSES_GITHUB_TOKEN')
    release = json.loads(obter(API + '/latest', 'application/vnd.github+json', token))
    tag = release['tag_name']
    if release.get('draft') or release.get('prerelease') or versão(tag) <= versoes_locais()[0][0]:
        return
    arquivos = [item for item in release['assets'] if item['name'] == ATUALIZACAO]
    if len(arquivos) != 1:
        raise ValueError('Pacote da versão indisponível.')
    item = arquivos[0]
    digest = item.get('digest') or ''
    id_arquivo = item['id']
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest) or type(id_arquivo) is not int or id_arquivo <= 0:
        raise ValueError('Metadados do pacote inválidos.')
    url = (f'{API}/assets/{id_arquivo}' if token else
           f'https://github.com/{REPO}/releases/download/{tag}/{ATUALIZACAO}')
    zip_bytes = obter(url, 'application/octet-stream', token)
    if sha256(zip_bytes).hexdigest() != digest.removeprefix('sha256:'):
        raise ValueError('A soma de verificação do pacote diverge.')
    with ZipFile(BytesIO(zip_bytes)) as pacote:
        if pacote.namelist() != [APP] or pacote.getinfo(APP).file_size > LIMITE:
            raise ValueError('Conteúdo inesperado na atualização.')
        código = pacote.read(APP)
    compile(código, APP, 'exec')

    VERSOES.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=VERSOES, prefix='.atualizacao-', delete=False) as provisório:
        provisório.write(código)
        caminho = Path(provisório.name)
    try:
        caminho.replace(VERSOES / (tag + '.pyw'))
    finally:
        caminho.unlink(missing_ok=True)


def checar():
    try:
        instalar_versão()
    except (BadZipFile, HTTPError, KeyError, OSError, RuntimeError, SyntaxError, TypeError, URLError, ValueError):
        # A instalação existente permanece utilizável quando o GitHub está indisponível.
        return


def consultar_atualização(tag_aberta):
    instalada, tag, _ = versoes_locais()[0]
    if instalada <= versão(tag_aberta):
        instalar_versão()
        instalada, tag, _ = versoes_locais()[0]
    return tag if instalada > versão(tag_aberta) else None


def abrir():
    comando = [sys.executable]
    if not getattr(sys, 'frozen', False):
        comando.append(__file__)
    for _, tag, arquivo in versoes_locais():
        os.environ['REPASSES_VERSAO_LOCAL'] = tag
        reiniciar = False

        def agendar_reinício():
            nonlocal reiniciar
            reiniciar = True

        try:
            runpy.run_path(str(arquivo), run_name='__main__', init_globals={
                'consultar_atualização': consultar_atualização,
                'agendar_reinício': agendar_reinício,
            })
        except Exception:
            if arquivo == PASTA / APP:
                raise
            try:
                arquivo.rename(arquivo.with_suffix(f'.{os.getpid()}.falha'))
            except OSError:
                pass
            continue
        if reiniciar:
            try:
                subprocess.Popen(comando)
            except OSError:
                from tkinter import messagebox
                messagebox.showerror('Atualização pronta', 'Abra novamente pelo atalho para aplicar a atualização.')
        return


def testar_instalação():
    from datetime import date, timedelta
    from time import monotonic, sleep
    import tkinter as tk
    from pypdf import PdfReader, PdfWriter

    pdf = BytesIO()
    escritor = PdfWriter()
    escritor.add_blank_page(100, 100)
    escritor.write(pdf)
    pdf.seek(0)
    if len(PdfReader(pdf).pages) != 1:
        raise RuntimeError('Falha ao ler o PDF de teste.')

    módulo = runpy.run_path(str(PASTA / APP))
    raiz = tk.Tk()
    raiz.withdraw()
    reinícios = []
    try:
        with TemporaryDirectory() as pasta:
            repo = módulo['Repositorio'](Path(pasta) / 'repasses.sqlite3')
            try:
                agora = date.today()
                anterior = agora.replace(day=1) - timedelta(days=1)
                demonstrativo = pdf.getvalue()
                for índice, pagamento in enumerate([agora] * 15 + [anterior]):
                    repo.cadastrar({
                        'clinica': 'Promed Especialidades Médicas', 'cnpj': '04.790.927/0001-23',
                        'medico': f'Médico de teste {índice:02d}', 'cpf': '123.456.789-09',
                        'periodo': 'Demonstrativo de teste', 'cidade': 'Guanambi - BA',
                        'valor': '123,45', 'data': pagamento.strftime('%d/%m/%Y'),
                        'forma': 'Pix', 'referencia_pix': '',
                    }, demonstrativo, None)
                consultas = iter((OSError('Conexão indisponível no teste'), 'v99.0.0'))

                def consultar(_tag):
                    resultado = next(consultas)
                    if isinstance(resultado, OSError):
                        raise resultado
                    return resultado

                app = módulo['Aplicativo'](raiz, repo, verificar_versão=consultar,
                                           reiniciar=lambda: reinícios.append(True))

                def esperar_status(texto):
                    limite = monotonic() + 4
                    while monotonic() < limite:
                        raiz.update()
                        if texto in app.status_atualização.cget('text'):
                            return
                        sleep(0.03)
                    raise RuntimeError(f'O status da atualização não mostrou {texto!r}.')

                raiz.deiconify()
                esperar_status('Não foi possível')
                app.abrir_sincronização()
                raiz.update()
                sincronização = next(janela for janela in raiz.winfo_children() if isinstance(janela, tk.Toplevel))
                if sincronização.title() != 'Sincronização':
                    raise RuntimeError('A tela de sincronização não abriu.')
                sincronização.destroy()
                módulo['preparar_réplica'](repo.db)
                chave = módulo['gerar_chave_sincronização']()
                servidor = módulo['iniciar_servidor_sincronização'](repo.caminho, chave, porta=0)
                try:
                    pedir = módulo['protocolo_sincronização'](f'http://127.0.0.1:{servidor.server_port}', chave)
                    _, pendentes, _, _ = módulo['sincronizar_repasses'](repo.caminho, pedir)
                    if pendentes != 4:
                        raise RuntimeError('A fila inicial de sincronização não foi processada.')
                    _, pendentes, _, _ = módulo['sincronizar_repasses'](repo.caminho, pedir)
                    if pendentes:
                        raise RuntimeError('A sincronização deixou registros na fila.')
                finally:
                    servidor.shutdown()
                    servidor.server_close()
                if len(app.lista.get_children()) != 15:
                    raise RuntimeError('O histórico mensal não foi carregado.')
                for tamanho in ('1010x650', '1320x790', '1080x680'):
                    raiz.geometry(tamanho)
                    raiz.update()
                app.mostrar_histórico()
                app.busca.set('Médico de teste 15')
                limite = monotonic() + 3
                while app.timer_filtros is not None and monotonic() < limite:
                    raiz.update()
                    sleep(0.03)
                if len(app.lista.get_children()) != 1:
                    raise RuntimeError('A busca no histórico completo não encontrou o recibo.')
                app.novo()
                raiz.update()
                if not app.assistente.guardar_e_fechar():
                    raise RuntimeError('Falha ao fechar a janela do recibo.')
                app.botão_atualização.invoke()
                esperar_status('v99.0.0 baixada')
                app.botão_atualização.invoke()
                limite = monotonic() + 8
                while not reinícios and monotonic() < limite:
                    raiz.update()
                    sleep(0.03)
                if not reinícios:
                    raise RuntimeError('O backup local não liberou a reinicialização para atualizar.')
            finally:
                repo.db.close()
    finally:
        if not reinícios:
            raiz.destroy()


if __name__ == '__main__':
    argumentos = sys.argv[1:]
    if argumentos == ['--verificar']:
        checar()
    elif argumentos == ['--testar-instalacao']:
        testar_instalação()
    else:
        abrir()
