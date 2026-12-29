"""Aplicativo local para preparar e arquivar repasses de honorários."""
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
import re
import sqlite3
import sys
from threading import Thread
from queue import Empty, Queue
from urllib.request import urlopen
from zipfile import BadZipFile
import zlib
from tempfile import TemporaryDirectory
import textwrap
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

ASSINADOR = 'https://assinador.iti.br/'
VALIDAR = 'https://validar.iti.gov.br/'
MAX_DOCUMENTO = 20 * 1024 * 1024
FONTE_LEITOR = (
    'https://files.pythonhosted.org/packages/3f/4b/'
    '77e8ad4ac42c9d93600f40541a50e9feb3a61d2bbee2d76f659346072051/'
    'pypdf-6.21.4-py3-none-any.whl'
)
SHA_LEITOR = '33e4fb41ca352810eb4e9838aa0d82d6888a5f8bf682f43e99cce5faa666255c'
PALETA = {'fundo': '#EDF2FB', 'branco': '#FFFFFF', 'marinho': '#071845',
          'azul': '#163CBB', 'texto': '#13244A', 'suave': '#49597C', 'borda': '#C8D5EE'}
PASTA_DADOS = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share') / 'RepassesClinica'
DOCUMENTOS = {
    'demonstrativo': ('Demonstrativo do repasse', 'demonstrativo.pdf'),
    'recibo': ('Recibo para assinatura', 'recibo-para-assinar.pdf'),
    'pix': ('Comprovante do Pix', 'comprovante-pix'),
    'assinado': ('Recibo assinado', 'recibo-assinado.pdf'),
}
CAMPOS = (
    ('clinica', 'Nome da clínica'), ('cnpj', 'CNPJ da clínica'),
    ('medico', 'Nome do médico'), ('cpf', 'CPF do médico'),
    ('periodo', 'Período do repasse'), ('valor', 'Valor pago (R$)'),
    ('data', 'Data do Pix (DD/MM/AAAA)'), ('cidade', 'Local do pagamento (cidade/UF)'),
)


def brl(centavos):
    inteiro, decimal = divmod(centavos, 100)
    return f"R$ {inteiro:,}".replace(',', '.') + f',{decimal:02d}'


def ler_valor(valor):
    if not re.fullmatch(r'(?:[0-9]{1,9}|[0-9]{1,3}(?:\.[0-9]{3}){1,2})(?:,[0-9]{1,2})?', valor):
        raise ValueError('Informe o valor no formato brasileiro, como 1.250,00.')
    inteiro, _, decimal = valor.replace('.', '').partition(',')
    centavos = int(inteiro) * 100 + int(decimal.ljust(2, '0'))
    if centavos <= 0:
        raise ValueError('Informe um valor maior que zero.')
    return centavos


def validar(dados):
    dados = {chave: ' '.join(valor.split()) for chave, valor in dados.items()}
    for chave, titulo in CAMPOS:
        if not 1 <= len(dados[chave]) <= 120:
            raise ValueError(f'Preencha o campo {titulo} com até 120 caracteres.')
    for chave, regex, titulo in (
        ('cnpj', r'[A-Z0-9]{12}[0-9]{2}', 'CNPJ'),
        ('cpf', r'[0-9]{11}', 'CPF'),
    ):
        if not re.fullmatch(regex, re.sub(r'[./\s-]', '', dados[chave]).upper()):
            raise ValueError(f'Confira o formato do {titulo}.')
    if len(dados['referencia_pix']) > 80:
        raise ValueError('O identificador do Pix deve ter até 80 caracteres.')
    try:
        dados['data'] = datetime.strptime(dados['data'], '%d/%m/%Y').date().isoformat()
    except ValueError as exc:
        raise ValueError('Informe uma data válida no formato DD/MM/AAAA.') from exc
    dados['centavos'] = ler_valor(dados.pop('valor'))
    return dados


def data_br(iso):
    return date.fromisoformat(iso).strftime('%d/%m/%Y')


def tipo_documento(conteudo, permite_imagem=False):
    if conteudo.startswith(b'%PDF-') and b'%%EOF' in conteudo[-2048:]:
        return '.pdf'
    if permite_imagem and conteudo.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if permite_imagem and conteudo.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    raise ValueError('Selecione um PDF válido.' if not permite_imagem else
                     'Selecione um comprovante em PDF, JPG ou PNG.')


def ler_documento(caminho, permite_imagem=False):
    with Path(caminho).open('rb') as arquivo:
        conteudo = arquivo.read(MAX_DOCUMENTO + 1)
    if len(conteudo) > MAX_DOCUMENTO:
        raise ValueError('O limite é de 20 MB por documento.')
    return conteudo, tipo_documento(conteudo, permite_imagem)


def instalar_leitor_pdf(pasta):
    """Instala a biblioteca de leitura verificada no perfil local."""
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / FONTE_LEITOR.rsplit('/', 1)[-1]
    if destino.is_file() and sha256(destino.read_bytes()).hexdigest() == SHA_LEITOR:
        return destino
    with urlopen(FONTE_LEITOR, timeout=15) as resposta:
        conteúdo = resposta.read(600_001)
    if sha256(conteúdo).hexdigest() != SHA_LEITOR:
        raise ValueError('A verificação de integridade do leitor de PDF falhou.')
    with TemporaryDirectory(dir=pasta) as staging:
        preparado = Path(staging) / destino.name
        preparado.write_bytes(conteúdo)
        preparado.replace(destino)
    return destino


def ler_demonstrativo(conteúdo, leitor):
    """Reconhece páginas individuais completas e separa o resumo geral."""
    documento = leitor.PdfReader(BytesIO(conteúdo))
    if documento.is_encrypted or not 1 <= len(documento.pages) <= 120:
        raise ValueError('Escolha um PDF sem senha, com até 120 páginas.')

    padrões = (
        re.compile(r'^USUÁRIO\s*:\s*(\S[^\r\n]*)$', re.I | re.M),
        re.compile(r'^PERÍODO\s*-\s*(\d{2}/\d{2}/\d{4})\s+ATÉ\s+(\d{2}/\d{2}/\d{4})$', re.I | re.M),
        re.compile(
            r'^TOTAL DO REPASSE\s*\(\+\)\s*CLÍNICA RECEBE\s*\(-\)\s*CLÍNICA PAGA\s*'
            r'([+-]?\s*(?:R\$\s*)?[0-9][0-9.]*,[0-9]{2})$', re.I | re.M),
    )
    páginas, nomes, resumos = [], set(), 0
    for número, página in enumerate(documento.pages, 1):
        # Normaliza os espaços por linha e mantém as fronteiras dos campos.
        texto = '\n'.join(' '.join(linha.split()) for linha in página.extract_text().splitlines())
        médico, períodos, total = (padrão.findall(texto) for padrão in padrões)
        if not médico and not total and re.search(r'^RESUMO DO RELATÓRIO$', texto, re.I | re.M):
            resumos += 1
            continue
        if any(len(resultado) != 1 for resultado in (médico, períodos, total)):
            raise ValueError(
                f'A página {número} não tem um demonstrativo individual completo. '
                'Use o cadastro manual e anexe somente o PDF individual do médico.')
        nome = médico[0]
        if nome.casefold() in nomes:
            raise ValueError('O relatório tem um nome repetido. Revise os PDFs individuais antes de enviar.')
        nomes.add(nome.casefold())
        início, fim = períodos[0]
        if datetime.strptime(início, '%d/%m/%Y') > datetime.strptime(fim, '%d/%m/%Y'):
            raise ValueError(f'O período da página {número} é inválido.')
        páginas.append((nome, f'{início} a {fim}', total[0], número))
    if not páginas:
        raise ValueError('O PDF não tem demonstrativos individuais identificáveis.')
    return documento, páginas, resumos


def extrair_página(documento, número, leitor):
    escritor = leitor.PdfWriter()
    escritor.add_page(documento.pages[número - 1], excluded_keys=(
        '/Annots', '/AA', '/Metadata', '/PieceInfo', '/PresSteps', '/B', '/Thumb',
        '/AF', '/StructParents', '/Trans', '/Dur',
    ))
    conteúdo = BytesIO()
    escritor.write(conteúdo)
    return conteúdo.getvalue()


def logo_rgb(imagem):
    # Tk converte o PNG original em RGB para incorporar no PDF.
    dados = imagem.tk.call(str(imagem), 'data', '-format', 'ppm')
    cabeçalho = re.match(rb'P6\s+(\d+)\s+(\d+)\s+255\r?\n', dados)
    if not cabeçalho:
        raise ValueError('Não foi possível ler as cores do logo.')
    largura, altura = cabeçalho.groups()
    pixels = dados[cabeçalho.end():]
    largura, altura = int(largura), int(altura)
    if len(pixels) != largura * altura * 3:
        raise ValueError('Não foi possível ler as cores do logo.')
    return largura, altura, pixels


def gerar_recibo(dados, codigo, logo=None):
    def texto(valor, x, y, fonte='M', tamanho=11, cor='0.08 0.14 0.29'):
        try:
            hex_pdf = valor.encode('cp1252').hex()
        except UnicodeEncodeError as exc:
            raise ValueError('Há um caractere incompatível com o PDF. Confira os dados do recibo.') from exc
        comandos.append(f'BT {cor} rg /{fonte} {tamanho} Tf 1 0 0 1 {x} {y} Tm <{hex_pdf}> Tj ET')

    def bloco(valor, x, y, largura, **estilo):
        tamanho = estilo.get('tamanho', 11)

        def largura_aproximada(linha):
            return tamanho * sum(
                0.99 if letra in 'MWm@—%' else 0.34 if letra in ' .,:;!ilI-1' else
                0.76 if letra.isupper() else 0.60 for letra in linha
            )

        linhas = []
        for parágrafo in textwrap.wrap(valor, max(1, int(largura / (tamanho * 0.54)))):
            while largura_aproximada(parágrafo) > largura:
                limite = len(parágrafo) - 1
                while largura_aproximada(parágrafo[:limite]) > largura:
                    limite -= 1
                quebra = parágrafo.rfind(' ', 0, limite + 1)
                corte = quebra if quebra > 0 else limite
                linhas.append(parágrafo[:corte])
                parágrafo = parágrafo[corte:].lstrip()
            linhas.append(parágrafo)
        for índice, linha in enumerate(linhas):
            texto(linha, x, y - índice * 16, **estilo)
        return y - len(linhas) * 16

    comandos = ['0.05 0.12 0.32 rg 0 833 595 9 re f',
                '0.92 0.95 1 rg 42 534 511 106 re f',
                '0.79 0.84 0.94 RG 42 237 m 553 237 l S']
    azul, cinza = '0.08 0.24 0.67', '0.25 0.32 0.47'
    bloco(dados['clinica'], 42, 784, 365, fonte='H', tamanho=13, cor=azul)
    texto(f"CNPJ {dados['cnpj']}", 42, 729, tamanho=9, cor=cinza)
    texto('Recibo de quitação de repasse', 42, 692, fonte='H', tamanho=23)
    texto(f'REPASSE {codigo}', 42, 666, tamanho=9, cor=azul)
    texto('VALOR RECEBIDO · PIX', 57, 619, fonte='H', tamanho=9, cor=cinza)
    texto(brl(dados['centavos']), 57, 584, fonte='H', tamanho=24, cor=azul)
    bloco(f"Período: {dados['periodo']}", 57, 562, 475, tamanho=9, cor=cinza)
    texto('Declaração de recebimento', 42, 513, fonte='H', tamanho=14)
    declaração = (
        f"Eu, {dados['medico']}, CPF {dados['cpf']}, declaro que recebi de {dados['clinica']}, "
        f"CNPJ {dados['cnpj']}, o valor de {brl(dados['centavos'])}, pago por Pix em "
        f"{data_br(dados['data'])}, em {dados['cidade']}, referente ao repasse de honorários do "
        f"período de {dados['periodo']}. Dou quitação ao valor deste repasse."
    )
    y = bloco(declaração, 42, 487, 512, tamanho=11)
    if dados['referencia_pix']:
        bloco(f"Identificador do Pix: {dados['referencia_pix']}", 42, y - 10, 512, tamanho=9, cor=cinza)
    texto('Assinatura eletrônica do recebedor', 42, 215, fonte='H', tamanho=11)
    texto('Documento emitido para confirmação do repasse de honorários.', 42, 45, tamanho=9, cor=cinza)

    recursos = ''
    objetos_extra = []
    if logo:
        largura, altura, pixels = logo
        escala = min(130 / largura, 110 / altura)
        w, h = largura * escala, altura * escala
        comandos.append(f'q {w:.2f} 0 0 {h:.2f} {553-w:.2f} {806-h:.2f} cm /Logo Do Q')
        dados_imagem = zlib.compress(pixels).hex() + '>\n'
        recursos = ' /XObject << /Logo 7 0 R >>'
        objetos_extra.append(
            f'<< /Type /XObject /Subtype /Image /Width {largura} /Height {altura}'
            f' /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter [/ASCIIHexDecode /FlateDecode]'
            f' /Length {len(dados_imagem)} >>\nstream\n{dados_imagem}endstream'
        )
    fluxo = '\n'.join(comandos) + '\n'
    objetos = [
        '<< /Type /Catalog /Pages 2 0 R >>',
        '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] '
        f'/Resources << /Font << /H 4 0 R /M 5 0 R >>{recursos} >> /Contents 6 0 R >>',
        '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>',
        '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
        f'<< /Length {len(fluxo)} >>\nstream\n{fluxo}endstream',
        *objetos_extra,
    ]
    pdf = '%PDF-1.4\n'
    posições = []
    for número, objeto in enumerate(objetos, 1):
        posições.append(len(pdf))
        pdf += f'{número} 0 obj\n{objeto}\nendobj\n'
    início = len(pdf)
    total = len(objetos) + 1
    pdf += f'xref\n0 {total}\n0000000000 65535 f \n'
    pdf += ''.join(f'{posição:010} 00000 n \n' for posição in posições)
    pdf += f'trailer\n<< /Size {total} /Root 1 0 R >>\nstartxref\n{início}\n%%EOF\n'
    return pdf.encode('ascii')


def mensagem(repasse):
    assunto = f"Repasse de honorários — {repasse['periodo']} — {repasse['clinica']}"
    corpo = (
        f"Olá, {repasse['medico']}.\n\n"
        f"Seguem o demonstrativo do período de {repasse['periodo']} e o recibo do Pix "
        f"de {brl(repasse['centavos'])}, realizado em {data_br(repasse['data'])}.\n\n"
        f"Após conferir o recebimento, acesse {ASSINADOR} com sua conta Gov.br prata ou ouro, "
        "carregue apenas o PDF do recibo e autorize a assinatura. Baixe o PDF assinado e "
        "responda a este e-mail com esse arquivo anexado.\n\n"
        f"Obrigado,\n{repasse['clinica']}"
    )
    return assunto, corpo


class Repositorio:
    def __init__(self, caminho):
        caminho.parent.mkdir(parents=True, exist_ok=True)
        if os.name != 'nt':
            caminho.parent.chmod(0o700)
        self.db = sqlite3.connect(caminho)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys = ON')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS repasse (
                id TEXT PRIMARY KEY, clinica TEXT NOT NULL, cnpj TEXT NOT NULL,
                medico TEXT NOT NULL, cpf TEXT NOT NULL, periodo TEXT NOT NULL,
                centavos INTEGER NOT NULL, data TEXT NOT NULL, cidade TEXT NOT NULL,
                referencia_pix TEXT NOT NULL, criado TEXT NOT NULL, enviado TEXT
            );
            CREATE TABLE IF NOT EXISTS perfil (
                chave TEXT PRIMARY KEY, valor BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS documento (
                repasse TEXT REFERENCES repasse(id), tipo TEXT NOT NULL,
                nome TEXT NOT NULL, conteudo BLOB NOT NULL,
                PRIMARY KEY (repasse, tipo)
            );
        ''')

    def perfil(self):
        return dict(self.db.execute('SELECT chave, valor FROM perfil'))

    def salvar_perfil(self, valores):
        with self.db:
            self.db.executemany(
                'INSERT INTO perfil(chave, valor) VALUES (?, ?) '
                'ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor', valores.items()
            )

    def cadastrar(self, dados, demonstrativo, comprovante, logo=None):
        dados = validar(dados)
        codigo = uuid4().hex[:12].upper()
        if isinstance(demonstrativo, bytes):
            if len(demonstrativo) > MAX_DOCUMENTO:
                raise ValueError('A página do demonstrativo excede o limite de 20 MB.')
            tipo_documento(demonstrativo)
        else:
            demonstrativo, _ = ler_documento(demonstrativo)
        recibo = gerar_recibo(dados, codigo, logo)
        pix = ler_documento(comprovante, True) if comprovante else None
        dados.update(id=codigo, criado=datetime.now().isoformat(timespec='seconds'))
        colunas = ', '.join(dados)
        valores = ', '.join(':' + chave for chave in dados)
        with self.db:
            self.db.execute(f'INSERT INTO repasse ({colunas}) VALUES ({valores})', dados)
            self._guardar(codigo, 'demonstrativo', 'demonstrativo.pdf', demonstrativo)
            self._guardar(codigo, 'recibo', 'recibo-para-assinar.pdf', recibo)
            if pix:
                self._guardar(codigo, 'pix', 'comprovante-pix' + pix[1], pix[0])
        return codigo

    def _guardar(self, codigo, tipo, nome, conteudo):
        self.db.execute('''
            INSERT INTO documento (repasse, tipo, nome, conteudo) VALUES (?, ?, ?, ?)
            ON CONFLICT (repasse, tipo) DO UPDATE SET nome=excluded.nome, conteudo=excluded.conteudo
        ''', (codigo, tipo, nome, conteudo))

    def anexar(self, codigo, tipo, caminho):
        if tipo not in ('pix', 'assinado'):
            raise ValueError('Tipo de anexo inválido.')
        conteudo, extensão = ler_documento(caminho, tipo == 'pix')
        if tipo == 'assinado' and conteudo == self.documento(codigo, 'recibo')['conteudo']:
            raise ValueError('Este é o recibo original. Selecione o PDF devolvido pelo médico após assinar.')
        nome = 'comprovante-pix' + extensão if tipo == 'pix' else 'recibo-assinado.pdf'
        with self.db:
            self._guardar(codigo, tipo, nome, conteudo)

    def listar(self):
        return self.db.execute('''
            SELECT r.*, EXISTS(SELECT 1 FROM documento d WHERE d.repasse=r.id AND d.tipo='assinado') assinado
            FROM repasse r ORDER BY r.criado DESC, r.id DESC
        ''').fetchall()

    def repasse(self, codigo):
        return self.db.execute('SELECT * FROM repasse WHERE id=?', (codigo,)).fetchone()

    def arquivos(self, codigo):
        return dict(self.db.execute('SELECT tipo, nome FROM documento WHERE repasse=?', (codigo,)))

    def documento(self, codigo, tipo):
        return self.db.execute('SELECT nome, conteudo FROM documento WHERE repasse=? AND tipo=?',
                               (codigo, tipo)).fetchone()

    def registrar_envio(self, codigo):
        with self.db:
            self.db.execute('UPDATE repasse SET enviado=? WHERE id=? AND enviado IS NULL',
                            (datetime.now().isoformat(timespec='minutes'), codigo))

    def exportar_envio(self, codigo, destino):
        pasta = Path(destino) / ('Envio-' + codigo + '-' + uuid4().hex[:6])
        with TemporaryDirectory(prefix='.repasses-', dir=destino) as temporária:
            preparo = Path(temporária) / 'arquivos'
            preparo.mkdir(mode=0o700)
            for tipo in ('demonstrativo', 'recibo'):
                arquivo = self.documento(codigo, tipo)
                (preparo / arquivo['nome']).write_bytes(arquivo['conteudo'])
            assunto, corpo = mensagem(self.repasse(codigo))
            (preparo / 'mensagem.txt').write_text(f'Assunto: {assunto}\n\n{corpo}\n', encoding='utf-8')
            preparo.rename(pasta)
        return pasta

    def backup(self, destino):
        # Exige um arquivo novo para preservar cópias anteriores e a base original.
        with Path(destino).open('xb'):
            pass
        try:
            with closing(sqlite3.connect(destino)) as cópia:
                self.db.backup(cópia)
        except Exception:
            Path(destino).unlink(missing_ok=True)
            raise


def linha_status(repasse):
    if repasse['assinado']:
        return 'Recibo arquivado'
    if repasse['enviado']:
        return 'Aguardando assinatura'
    return 'Pronto para envio'


class Aplicativo:
    def __init__(self, raiz, repositorio):
        self.raiz = raiz
        self.repo = repositorio
        versão_local = os.environ.get('REPASSES_VERSAO_LOCAL', '')
        raiz.title(' '.join(filter(None, ('Repasses da clínica', versão_local))))
        raiz.geometry('1050x740')
        raiz.minsize(850, 640)
        raiz.option_add('*Font', 'TkDefaultFont')
        estilo = ttk.Style(raiz)
        estilo.theme_use('clam')
        estilo.configure('TFrame', background=PALETA['fundo'])
        estilo.configure('TLabel', background=PALETA['fundo'], foreground=PALETA['texto'])
        estilo.configure('TLabelframe', background=PALETA['fundo'], bordercolor=PALETA['borda'])
        estilo.configure('TLabelframe.Label', background=PALETA['fundo'], foreground=PALETA['marinho'])
        estilo.configure('Treeview', rowheight=30, fieldbackground=PALETA['branco'],
                         foreground=PALETA['texto'], bordercolor=PALETA['borda'])
        estilo.configure('Treeview.Heading', background='#DCE7FB', foreground=PALETA['marinho'])
        estilo.map('Treeview', background=[('selected', PALETA['azul'])],
                   foreground=[('selected', PALETA['branco'])])
        estilo.configure('TButton', background=PALETA['branco'], foreground=PALETA['texto'],
                         bordercolor=PALETA['borda'], padding=(10, 6))
        estilo.map('TButton', background=[('active', '#DCE7FB')])
        estilo.configure('Primary.TButton', background=PALETA['azul'], foreground=PALETA['branco'],
                         bordercolor=PALETA['azul'], padding=(10, 6))
        estilo.map('Primary.TButton', background=[('active', '#0D2E9B')],
                   foreground=[('disabled', '#DEEAFF')])
        estilo.configure('Section.TLabel', font=('TkDefaultFont', 12, 'bold'))

        cabeçalho = tk.Frame(raiz, background=PALETA['marinho'], padx=24, pady=16)
        cabeçalho.pack(fill='x')
        marca = tk.Frame(cabeçalho, background=PALETA['marinho'])
        marca.pack(side='left')
        self.marca = tk.Label(marca, background=PALETA['branco'], borderwidth=0)
        self.título = tk.Label(marca, text='Repasses da clínica', background=PALETA['marinho'],
                               foreground=PALETA['branco'], font=('TkDefaultFont', 19, 'bold'))
        self.título.pack(anchor='w', side='left')
        ttk.Button(cabeçalho, text='Identidade da clínica', command=self.editar_perfil).pack(side='right')

        base = ttk.Frame(raiz, padding=(20, 15))
        base.pack(fill='both', expand=True)
        topo = ttk.Frame(base)
        topo.pack(fill='x', pady=(0, 13))
        self.importar = ttk.Button(topo, text='Importar PDF de repasses', command=self.importar_pdf,
                                   style='Primary.TButton')
        self.importar.pack(side='left')
        ttk.Button(topo, text='Novo repasse manual', command=self.novo).pack(side='left', padx=8)
        ttk.Button(topo, text='Fazer backup', command=self.backup).pack(side='right')

        ttk.Label(base, text='Histórico de repasses', style='Section.TLabel').pack(anchor='w', pady=(0, 6))
        lista = ttk.Frame(base)
        lista.pack(fill='both', expand=True)
        colunas = ('medico', 'periodo', 'valor', 'situação')
        self.lista = ttk.Treeview(lista, columns=colunas, show='headings', selectmode='browse', height=6)
        for chave, título, largura in zip(colunas,
                ('Médico', 'Período', 'Valor pago', 'Situação'), (215, 210, 115, 175)):
            self.lista.heading(chave, text=título)
            self.lista.column(chave, width=largura, minwidth=95,
                              anchor='e' if chave == 'valor' else 'w')
        barra = ttk.Scrollbar(lista, orient='vertical', command=self.lista.yview)
        self.lista.configure(yscrollcommand=barra.set)
        barra.pack(side='right', fill='y')
        self.lista.pack(side='left', fill='both', expand=True)
        self.lista.bind('<<TreeviewSelect>>', self.atualizar_detalhe)

        self.detalhe = ttk.LabelFrame(base, text='Documentos e envio', padding=12)
        self.detalhe.pack(fill='x', pady=(14, 0))
        self.info = ttk.Label(self.detalhe)
        self.info.grid(row=0, column=0, columnspan=3, sticky='w', pady=(0, 8))
        self.detalhe.columnconfigure(0, weight=1)
        self.linhas = {}
        for linha, (tipo, (titulo, _)) in enumerate(DOCUMENTOS.items(), 1):
            etiqueta = ttk.Label(self.detalhe, text=titulo)
            etiqueta.grid(row=linha, column=0, sticky='w', pady=3)
            salvar = ttk.Button(self.detalhe, text='Salvar cópia',
                                command=lambda chave=tipo: self.salvar_cópia(chave))
            salvar.grid(row=linha, column=1, sticky='ew', padx=(8, 0), pady=3)
            anexar = None
            if tipo in ('pix', 'assinado'):
                anexar = ttk.Button(self.detalhe, text='Anexar',
                                    command=lambda chave=tipo: self.anexar(chave))
                anexar.grid(row=linha, column=2, sticky='ew', padx=(8, 0), pady=3)
            self.linhas[tipo] = etiqueta, salvar, anexar

        ações = ttk.Frame(self.detalhe)
        ações.grid(row=5, column=0, columnspan=3, sticky='w', pady=(9, 0))
        self.preparar = ttk.Button(ações, text='Preparar envio', command=self.preparar_envio)
        self.preparar.pack(side='left')
        self.marcar = ttk.Button(ações, text='Marcar como enviado', command=self.marcar_enviado)
        self.marcar.pack(side='left', padx=8)
        ttk.Button(ações, text='Validar no ITI', command=self.abrir_validador).pack(side='left')
        self.aviso = ttk.Label(base, text='Os registros são armazenados neste computador.')
        self.aviso.pack(anchor='w', pady=(10, 0))
        self.recarregar()
        self.aplicar_perfil()

    def aplicar_perfil(self):
        self.perfil = self.repo.perfil()
        self.imagem_logo = None
        self.logo_recibo = None
        self.marca.pack_forget()
        if self.perfil.get('logo'):
            imagem = tk.PhotoImage(master=self.raiz, data=self.perfil['logo'], format='png')
            tamanho = max(imagem.width(), imagem.height())
            self.imagem_logo = imagem.subsample(max(1, (tamanho + 59) // 60))
            self.logo_recibo = logo_rgb(imagem.subsample(max(1, (tamanho + 460) // 461)))
            self.marca.configure(image=self.imagem_logo)
            self.marca.pack(side='left', before=self.título, padx=(0, 12))
        nome = self.perfil.get('clinica')
        self.título.configure(text='Repasses da clínica' if not nome else nome)

    def editar_perfil(self):
        janela = self.janela('Identidade da clínica')
        quadro = ttk.Frame(janela, padding=18)
        quadro.pack(fill='both', expand=True)
        dados = {}
        for linha, (chave, título) in enumerate((CAMPOS[0], CAMPOS[1], CAMPOS[-1])):
            ttk.Label(quadro, text=título).grid(row=2*linha, column=0, sticky='w')
            variável = tk.StringVar(janela, value=self.perfil.get(chave, ''))
            dados[chave] = variável
            ttk.Entry(quadro, textvariable=variável, width=44).grid(
                row=2*linha+1, column=0, sticky='ew', pady=(3, 9))
        logo = self.perfil.get('logo', b'')
        estado = tk.StringVar(janela, value='Logo configurado' if logo else 'Nenhum logo configurado')

        def escolher():
            nonlocal logo
            caminho = filedialog.askopenfilename(parent=janela, title='Escolher logo',
                                                  filetypes=[('Imagem PNG', '*.png')])
            if not caminho:
                return
            try:
                with Path(caminho).open('rb') as arq:
                    conteúdo = arq.read(2_000_001)
                if len(conteúdo) > 2_000_000 or not conteúdo.startswith(b'\x89PNG\r\n\x1a\n'):
                    raise ValueError('Selecione um PNG de até 2 MB.')
                largura = int.from_bytes(conteúdo[16:20], 'big')
                altura = int.from_bytes(conteúdo[20:24], 'big')
                if not 1 <= largura <= 1500 or not 1 <= altura <= 1500:
                    raise ValueError('Selecione um PNG de até 1.500 pixels de largura e altura.')
                imagem = tk.PhotoImage(master=janela, data=conteúdo, format='png')
                logo_rgb(imagem)
                logo = conteúdo
                estado.set(Path(caminho).name)
            except (OSError, ValueError, tk.TclError) as erro:
                messagebox.showerror('Logo indisponível', str(erro), parent=janela)

        def salvar():
            perfil = {chave: ' '.join(valor.get().split()) for chave, valor in dados.items()}
            if not perfil['clinica'] or any(len(valor) > 120 for valor in perfil.values()):
                messagebox.showerror('Confira os dados', 'Informe o nome da clínica e use até 120 caracteres por campo.',
                                     parent=janela)
                return
            self.repo.salvar_perfil({**perfil, 'logo': logo})
            self.aplicar_perfil()
            janela.destroy()
            self.aviso.configure(text='Identidade salva. Os próximos recibos usarão os dados da clínica.')

        ttk.Label(quadro, textvariable=estado).grid(row=6, column=0, sticky='w')
        ttk.Button(quadro, text='Escolher logo PNG', command=escolher).grid(
            row=7, column=0, sticky='w', pady=(5, 10))
        ttk.Button(quadro, text='Salvar identidade', command=salvar, style='Primary.TButton').grid(
            row=8, column=0, sticky='e')

    def importar_pdf(self):
        caminho = filedialog.askopenfilename(parent=self.raiz, title='Selecione o PDF de repasses',
                                               filetypes=[('PDF', '*.pdf')])
        if not caminho:
            return
        self.importar.configure(state='disabled')
        self.aviso.configure(text='Lendo o relatório. Na primeira importação, o leitor pode levar alguns segundos.')
        resultado = Queue()

        def ler():
            try:
                conteúdo, _ = ler_documento(caminho)
                try:
                    import pypdf
                except ModuleNotFoundError:
                    dependência = instalar_leitor_pdf(PASTA_DADOS / 'componentes')
                    sys.path.append(str(dependência))
                    import pypdf
                documento, páginas, resumos = ler_demonstrativo(conteúdo, pypdf)
                resultado.put((pypdf, documento, páginas, resumos))
            except Exception as erro:
                resultado.put(erro)

        def concluir():
            try:
                dados = resultado.get_nowait()
            except Empty:
                self.raiz.after(80, concluir)
                return
            self.importar.configure(state='normal')
            if isinstance(dados, Exception):
                self.aviso.configure(text='Importação indisponível. O cadastro manual continua disponível.')
                detalhe = str(dados) if isinstance(dados, (OSError, ValueError, BadZipFile)) else ''
                messagebox.showerror('Não foi possível ler o PDF',
                                     detalhe or 'Confira se o PDF está completo e tente novamente.',
                                     parent=self.raiz)
                return
            self.aviso.configure(text='Selecione o demonstrativo individual para registrar o Pix.')
            self.selecionar_página(*dados)

        Thread(target=ler, daemon=True).start()
        self.raiz.after(80, concluir)

    def selecionar_página(self, leitor, documento, páginas, resumos):
        janela = self.janela('Demonstrativos do relatório')
        quadro = ttk.Frame(janela, padding=17)
        quadro.pack(fill='both', expand=True)
        nota = f'{len(páginas)} demonstrativo(s) individual(is)'
        if resumos:
            nota += f' · {resumos} página(s) de resumo fora do envio'
        ttk.Label(quadro, text=nota).pack(anchor='w', pady=(0, 8))
        área = ttk.Frame(quadro)
        área.pack(fill='both', expand=True)
        tabela = ttk.Treeview(área, columns=('nome', 'periodo', 'total', 'página'),
                              show='headings', height=min(12, len(páginas)), selectmode='browse')
        for coluna, título, largura in (('nome', 'Nome no relatório', 235),
                ('periodo', 'Período', 192), ('total', 'Total no relatório', 142),
                ('página', 'Pág.', 55)):
            tabela.heading(coluna, text=título)
            tabela.column(coluna, width=largura, minwidth=50)
        barra = ttk.Scrollbar(área, orient='vertical', command=tabela.yview)
        tabela.configure(yscrollcommand=barra.set)
        barra.pack(side='right', fill='y')
        tabela.pack(side='left', fill='both', expand=True)
        for índice, linha in enumerate(páginas):
            tabela.insert('', 'end', iid=str(índice), values=linha)

        def abrir():
            seleção = tabela.selection()
            if not seleção:
                return
            nome, período, total, página = páginas[int(seleção[0])]
            try:
                conteúdo = extrair_página(documento, página, leitor)
            except Exception:
                messagebox.showerror('Falha ao separar a página',
                                     'Use o demonstrativo individual pelo cadastro manual.', parent=janela)
                return
            janela.grab_release()
            if self.novo((nome, período, total, página, conteúdo), janela):
                janela.grab_set()

        ttk.Label(quadro, text='Confira o nome e confirme o pagamento antes de emitir o recibo.',
                  wraplength=620).pack(anchor='w', pady=(9, 4))
        ttk.Button(quadro, text='Registrar repasse desta página', command=abrir,
                   style='Primary.TButton').pack(anchor='e')

    def selecionado(self):
        seleção = self.lista.selection()
        return seleção[0] if seleção else None

    def recarregar(self, codigo=None):
        for item in self.lista.get_children():
            self.lista.delete(item)
        for repasse in self.repo.listar():
            self.lista.insert('', 'end', iid=repasse['id'], values=(
                repasse['medico'], repasse['periodo'], brl(repasse['centavos']), linha_status(repasse)
            ))
        if codigo:
            self.lista.selection_set(codigo)
            self.lista.see(codigo)
        self.atualizar_detalhe()

    def atualizar_detalhe(self, _evento=None):
        codigo = self.selecionado()
        registro = self.repo.repasse(codigo) if codigo else None
        arquivos = self.repo.arquivos(codigo) if registro else {}
        if registro:
            self.info.configure(text=f"Repasse {codigo}   |   Pix em {data_br(registro['data'])}")
        else:
            self.info.configure(text='Selecione um repasse para ver seus documentos.')
        for tipo, (etiqueta, salvar, anexar) in self.linhas.items():
            presente = tipo in arquivos
            situação = ' · arquivado' if presente else ' · pendente' if registro else ''
            etiqueta.configure(text=DOCUMENTOS[tipo][0] + situação)
            salvar.configure(state='normal' if presente else 'disabled')
            if anexar:
                anexar.configure(state='normal' if registro else 'disabled',
                                 text='Substituir' if presente else 'Anexar')
        self.preparar.configure(state='normal' if registro else 'disabled')
        pode_marcar = registro and not registro['enviado'] and 'assinado' not in arquivos
        self.marcar.configure(state='normal' if pode_marcar else 'disabled')

    def janela(self, título):
        janela = tk.Toplevel(self.raiz)
        janela.title(título)
        janela.transient(self.raiz)
        janela.grab_set()
        return janela

    def novo(self, importado=None, anterior_janela=None):
        janela = self.janela('Novo repasse')
        if anterior_janela:
            janela.transient(anterior_janela)
        quadro = ttk.Frame(janela, padding=20)
        quadro.pack(fill='both', expand=True)
        quadro.columnconfigure((0, 1), weight=1)
        anteriores = self.repo.listar()
        anterior = anteriores[0] if anteriores else {}
        entradas = {}
        for índice, (chave, título) in enumerate(CAMPOS):
            linha, coluna = divmod(índice, 2)
            ttk.Label(quadro, text=título).grid(row=2*linha, column=coluna, sticky='w', padx=5)
            inicial = self.perfil.get(chave, '')
            if chave in ('clinica', 'cnpj', 'cidade') and not inicial and anteriores:
                inicial = anterior[chave]
            if importado and chave in ('medico', 'periodo'):
                inicial = importado[0] if chave == 'medico' else importado[1]
            if chave == 'data':
                inicial = date.today().strftime('%d/%m/%Y')
            variável = tk.StringVar(janela, value=inicial)
            entradas[chave] = variável
            campo = ttk.Entry(quadro, textvariable=variável, width=32)
            campo.grid(row=2*linha+1, column=coluna, sticky='ew', padx=5, pady=(2, 8))
            if índice == 0:
                campo.focus_set()
        ttk.Label(quadro, text='Identificador do Pix (opcional)').grid(row=8, column=0, sticky='w', padx=5)
        entradas['referencia_pix'] = tk.StringVar(janela)
        ttk.Entry(quadro, textvariable=entradas['referencia_pix']).grid(
            row=9, column=0, columnspan=2, sticky='ew', padx=5, pady=(2, 8))

        anexos = {'demonstrativo': importado[4]} if importado else {}

        def escolher(tipo, descrição):
            formatos = [('PDF', '*.pdf')] if tipo == 'demonstrativo' else [
                ('Comprovantes', ('*.pdf', '*.jpg', '*.jpeg', '*.png'))]
            arquivo = filedialog.askopenfilename(parent=janela, title=descrição, filetypes=formatos)
            if arquivo:
                anexos[tipo] = arquivo
                textos[tipo].set(f'{descrição}: {Path(arquivo).name}')

        textos = {}
        for linha, tipo, descrição in ((10, 'demonstrativo', 'Demonstrativo do sistema'),
                                      (11, 'pix', 'Comprovante Pix (opcional)')):
            textos[tipo] = tk.StringVar(janela, value=descrição)
            ttk.Label(quadro, textvariable=textos[tipo], wraplength=375).grid(
                row=linha, column=0, sticky='w', padx=5, pady=5)
            if importado and tipo == 'demonstrativo':
                textos[tipo].set(f'Demonstrativo individual: página {importado[3]}')
            else:
                ttk.Button(quadro, text='Escolher arquivo',
                           command=lambda chave=tipo, rótulo=descrição: escolher(chave, rótulo)).grid(
                    row=linha, column=1, sticky='e', padx=5, pady=5)
        orientação = 'Informe o valor do Pix efetivamente pago.'
        if importado:
            orientação = f'Total no relatório: {importado[2]}. {orientação}'
        ttk.Label(quadro, text=orientação, wraplength=500).grid(
            row=12, columnspan=2, sticky='w', padx=5, pady=(8, 0))

        def salvar():
            try:
                if 'demonstrativo' not in anexos:
                    raise ValueError('Escolha o PDF do demonstrativo exportado do sistema.')
                dados = {chave: variável.get() for chave, variável in entradas.items()}
                if not importado and not messagebox.askyesno(
                        'Conferir demonstrativo', 'O PDF anexado contém apenas o demonstrativo deste médico?',
                        parent=janela):
                    return
                if importado and dados['medico'].strip() != importado[0] and not messagebox.askyesno(
                        'Conferir destinatário',
                        'O nome informado difere do relatório. Confirma que esta página pertence ao médico?',
                        parent=janela):
                    return
                codigo = self.repo.cadastrar(dados, anexos['demonstrativo'], anexos.get('pix'), self.logo_recibo)
            except (OSError, ValueError, sqlite3.Error) as erro:
                messagebox.showerror('Não foi possível registrar', str(erro), parent=janela)
                return
            janela.destroy()
            self.recarregar(codigo)
            self.aviso.configure(text='Repasse registrado. Prepare o envio dos dois PDFs.')

        ttk.Button(quadro, text='Registrar repasse', command=salvar, style='Primary.TButton').grid(
            row=13, column=1, sticky='e', padx=5, pady=(12, 0))
        if anterior_janela:
            janela.wait_window()
            return anterior_janela.winfo_exists()

    def preparar_envio(self):
        codigo = self.selecionado()
        assunto, corpo = mensagem(self.repo.repasse(codigo))
        janela = self.janela('Preparar e-mail do repasse')
        quadro = ttk.Frame(janela, padding=18)
        quadro.pack(fill='both', expand=True)
        ttk.Label(quadro, text='E-mail ao médico', style='Section.TLabel').pack(anchor='w')
        ttk.Label(quadro, text='Salve os dois PDFs, copie a mensagem e envie pelo e-mail da clínica.',
                  wraplength=525).pack(anchor='w', pady=(4, 10))
        texto = tk.Text(quadro, wrap='word', width=72, height=15, font='TkDefaultFont', padx=8, pady=8)
        texto.pack(fill='both', expand=True)
        texto.insert('1.0', f'Assunto: {assunto}\n\n{corpo}')
        texto.configure(state='disabled')
        aviso = ttk.Label(quadro, wraplength=525)
        aviso.pack(anchor='w', pady=(6, 0))
        ações = ttk.Frame(quadro)
        ações.pack(anchor='w', pady=(6, 0))

        def copiar(texto, legenda):
            self.raiz.clipboard_clear()
            self.raiz.clipboard_append(texto)
            aviso.configure(text=f'{legenda} copiado.')

        def exportar():
            destino = filedialog.askdirectory(parent=janela, title='Escolha uma pasta para os arquivos do e-mail')
            if not destino:
                return
            try:
                pasta = self.repo.exportar_envio(codigo, destino)
                aviso.configure(text=f'Arquivos para envio em {pasta}')
            except OSError as erro:
                messagebox.showerror('Falha ao salvar os arquivos', str(erro), parent=janela)

        ttk.Button(ações, text='Salvar arquivos para envio', command=exportar).pack(side='left')
        ttk.Button(ações, text='Copiar assunto', command=lambda: copiar(assunto, 'Assunto')).pack(side='left', padx=6)
        ttk.Button(ações, text='Copiar mensagem', command=lambda: copiar(corpo, 'Texto')).pack(side='left')

    def marcar_enviado(self):
        codigo = self.selecionado()
        if messagebox.askyesno('Confirmar envio', 'O e-mail com os dois PDFs já foi enviado?', parent=self.raiz):
            try:
                self.repo.registrar_envio(codigo)
                self.recarregar(codigo)
            except sqlite3.Error as erro:
                messagebox.showerror('Falha ao registrar envio', str(erro), parent=self.raiz)

    def salvar_cópia(self, tipo):
        codigo = self.selecionado()
        arquivo = self.repo.documento(codigo, tipo)
        destino = filedialog.asksaveasfilename(parent=self.raiz, initialfile=arquivo['nome'],
                                                defaultextension=Path(arquivo['nome']).suffix)
        if destino:
            try:
                Path(destino).write_bytes(arquivo['conteudo'])
                self.aviso.configure(text='Cópia salva.')
            except OSError as erro:
                messagebox.showerror('Falha ao salvar a cópia', str(erro), parent=self.raiz)

    def anexar(self, tipo):
        codigo = self.selecionado()
        if tipo in self.repo.arquivos(codigo) and not messagebox.askyesno(
                'Substituir arquivo', 'Deseja substituir o documento arquivado?', parent=self.raiz):
            return
        formatos = ([('PDF', '*.pdf')] if tipo == 'assinado' else
                    [('Comprovantes', ('*.pdf', '*.jpg', '*.jpeg', '*.png'))])
        arquivo = filedialog.askopenfilename(parent=self.raiz, title=DOCUMENTOS[tipo][0], filetypes=formatos)
        if not arquivo:
            return
        try:
            self.repo.anexar(codigo, tipo, arquivo)
            self.recarregar(codigo)
            self.aviso.configure(text='Recibo arquivado. Confira a assinatura no ITI.' if tipo == 'assinado'
                                 else 'Comprovante de Pix arquivado.')
        except (OSError, ValueError, sqlite3.Error) as erro:
            messagebox.showerror('Falha ao anexar o documento', str(erro), parent=self.raiz)

    def backup(self):
        nome = f'repasses-backup-{datetime.now():%Y-%m-%d-%H%M%S}.sqlite3'
        destino = filedialog.asksaveasfilename(parent=self.raiz, initialfile=nome,
                                                defaultextension='.sqlite3')
        if not destino:
            return
        try:
            self.repo.backup(destino)
            self.aviso.configure(text='Backup salvo. Guarde a cópia em local de acesso restrito.')
        except (OSError, sqlite3.Error) as erro:
            messagebox.showerror('Falha no backup', str(erro), parent=self.raiz)

    @staticmethod
    def abrir_validador():
        import webbrowser
        webbrowser.open(VALIDAR)


def main():
    raiz = tk.Tk()
    try:
        repo = Repositorio(PASTA_DADOS / 'repasses.sqlite3')
    except (OSError, sqlite3.Error) as erro:
        messagebox.showerror('Não foi possível abrir os dados', str(erro), parent=raiz)
        raiz.destroy()
        return
    try:
        Aplicativo(raiz, repo)
        raiz.mainloop()
    finally:
        repo.db.close()


if __name__ == '__main__':
    main()
