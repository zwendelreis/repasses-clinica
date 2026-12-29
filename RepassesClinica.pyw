"""Aplicativo local para preparar e arquivar repasses de honorários."""
from calendar import monthrange
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
import json
import re
import sqlite3
from shutil import copyfileobj
import sys
import time
from threading import Thread
from typing import NamedTuple
from queue import Empty, Queue
from urllib.request import urlopen
from zipfile import BadZipFile
import zlib
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

ASSINADOR = 'https://www.gov.br/pt-br/servicos/assinatura-eletronica'
SERPRO = 'https://artefatos-assinador.serpro.gov.br/'
MÉTODOS_ASSINATURA = ('Gov.br', 'Certificado ICP-Brasil')
VALIDAR = 'https://validar.iti.gov.br/'
MAX_DOCUMENTO = 20 * 1024 * 1024
FONTE_LEITOR = (
    'https://files.pythonhosted.org/packages/3f/4b/'
    '77e8ad4ac42c9d93600f40541a50e9feb3a61d2bbee2d76f659346072051/'
    'pypdf-6.21.4-py3-none-any.whl'
)
SHA_LEITOR = '33e4fb41ca352810eb4e9838aa0d82d6888a5f8bf682f43e99cce5faa666255c'
PALETA = {'fundo': '#F4F6F9', 'branco': '#FFFFFF', 'marinho': '#111C35',
          'azul': '#2446A6', 'texto': '#17233B', 'suave': '#52617B', 'borda': '#DCE3ED',
          'tinta': '#EDF2FD', 'erro': '#A12E3A'}
CENTRAL = {'fundo': '#111827', 'nav': '#0D1525', 'painel': '#1A263A', 'borda': '#334763',
           'seleção': '#263B60', 'texto': '#F6F8FF', 'suave': '#AFBED6', 'azul': '#AAC2FF',
           'marinho': '#14254E', 'erro': '#FFB8BF'}
MESES = ('Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto',
         'Setembro', 'Outubro', 'Novembro', 'Dezembro')
PASTA_DADOS = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share') / 'RepassesClinica'
DOCUMENTOS = {
    'demonstrativo': ('Demonstrativo do repasse', 'demonstrativo.pdf'),
    'recibo': ('Recibo para assinatura', 'recibo-para-assinar.pdf'),
    'pix': ('Comprovante do pagamento', 'comprovante'),
    'assinado': ('Recibo assinado', 'recibo-assinado.pdf'),
}
DADOS_RECIBO = (
    ('medico', 'Nome do médico'), ('cpf', 'CPF do médico'),
    ('clinica', 'Nome da clínica'), ('cnpj', 'CNPJ da clínica'),
    ('periodo', 'Período do repasse'), ('cidade', 'Local do pagamento'),
)
FORMAS = ('Pix', 'Transferência bancária', 'Dinheiro', 'Cartão', 'Cheque', 'Outra')
ETAPAS = ('Relatório', 'Dados do recibo', 'Pagamento', 'Revisão')
SITUACOES = ('Pronto para envio', 'Aguardando assinatura', 'Recibo arquivado')


def limites_mês(referência):
    return referência.replace(day=1), referência.replace(day=monthrange(referência.year, referência.month)[1])


def intervalo_datas(texto_inicial, texto_final):
    def data_digitada(valor):
        valor = valor.strip()
        if not re.fullmatch(r'\d{2}/\d{2}/\d{4}', valor):
            raise ValueError
        return datetime.strptime(valor, '%d/%m/%Y').date()

    try:
        início, fim = map(data_digitada, (texto_inicial, texto_final))
    except ValueError as erro:
        raise ValueError('Informe duas datas válidas no formato DD/MM/AAAA.') from erro
    if início > fim:
        raise ValueError('A data inicial deve ser igual ou anterior à data final.')
    return início, fim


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


class CampoInvalido(ValueError):
    def __init__(self, campo, mensagem):
        super().__init__(mensagem)
        self.campo = campo


def validar_identidade(dados):
    identidade = {chave: ' '.join(dados[chave].split()) for chave, _ in DADOS_RECIBO}
    for chave, título in DADOS_RECIBO:
        if not identidade[chave]:
            raise CampoInvalido(chave, f'Preencha {título.lower()}.')
        if len(identidade[chave]) > 120:
            raise CampoInvalido(chave, f'Use até 120 caracteres em {título.lower()}.')
    for chave, padrão, título in (
        ('cnpj', r'[A-Z0-9]{12}[0-9]{2}', 'CNPJ'),
        ('cpf', r'[0-9]{11}', 'CPF'),
    ):
        if not re.fullmatch(padrão, re.sub(r'[./\s-]', '', identidade[chave]).upper()):
            raise CampoInvalido(chave, f'Confira o formato do {título}.')
    return identidade


def validar_pagamento(dados):
    try:
        centavos = ler_valor(dados['valor'].strip())
    except ValueError as erro:
        raise CampoInvalido('valor', str(erro)) from erro
    método = dados.get('forma', '').strip()
    if método not in FORMAS:
        raise CampoInvalido('forma', 'Selecione a forma de pagamento.')
    if método == 'Outra':
        método = ' '.join(dados.get('outra_forma', '').split())
        if not 1 <= len(método) <= 30:
            raise CampoInvalido('outra_forma', 'Informe a outra forma de pagamento em até 30 caracteres.')
    referência = ' '.join(dados.get('referencia_pix', '').split())
    if len(referência) > 80:
        raise CampoInvalido('referencia_pix', 'Use até 80 caracteres na referência do pagamento.')
    try:
        valor_data = dados['data'].strip()
        if not re.fullmatch(r'[0-9]{2}/[0-9]{2}/[0-9]{4}', valor_data):
            raise ValueError
        pagamento = datetime.strptime(valor_data, '%d/%m/%Y').date()
    except ValueError as erro:
        raise CampoInvalido('data', 'Informe uma data válida no formato DD/MM/AAAA.') from erro
    if pagamento > date.today():
        raise CampoInvalido('data', 'Informe a data de um pagamento já realizado.')
    return dict(forma=método, referencia_pix=referência, centavos=centavos, data=pagamento.isoformat())


def validar(dados):
    return validar_identidade(dados) | validar_pagamento(dados)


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


class Demonstrativo(NamedTuple):
    médico: str
    período: str
    total_médico: str
    página: int
    saldo: str


MOEDA_RELATÓRIO = r'[+-]?\s*(?:R\$\s*)?(?:[0-9]{1,12}|[0-9]{1,3}(?:\.[0-9]{3}){1,3}),[0-9]{2}'
USUÁRIO = re.compile(r'^USUÁRIO\s*:\s*(\S[^\r\n]*)$', re.I)
PERÍODO = re.compile(r'^PERÍODO\s*-\s*(\d{2}/\d{2}/\d{4})\s+ATÉ\s+(\d{2}/\d{2}/\d{4})$', re.I)
SALDO = re.compile(
    rf'^TOTAL DO REPASSE\s*\(\+\)\s*CLÍNICA RECEBE\s*\(-\)\s*CLÍNICA PAGA\s*'
    rf'({MOEDA_RELATÓRIO})$', re.I)
COLUNAS = re.compile(r'\bTOTAL\s+MÉDICO\s+CLÍNICA\s*$', re.I)


def ler_demonstrativo(conteúdo, leitor):
    """Lê o subtotal da coluna MÉDICO e o saldo, preservando os dois significados."""
    documento = leitor.PdfReader(BytesIO(conteúdo))
    if documento.is_encrypted or not 1 <= len(documento.pages) <= 120:
        raise ValueError('Escolha um PDF sem senha, com até 120 páginas.')

    páginas, nomes, resumos = [], set(), 0
    for número, página in enumerate(documento.pages, 1):
        linhas = [' '.join(linha.split()) for linha in página.extract_text().splitlines() if linha.strip()]
        médicos = [m[1] for linha in linhas if (m := USUÁRIO.fullmatch(linha))]
        períodos = [m.groups() for linha in linhas if (m := PERÍODO.fullmatch(linha))]
        saldos = [(índice, m[1]) for índice, linha in enumerate(linhas) if (m := SALDO.fullmatch(linha))]
        if not médicos and not saldos and 'RESUMO DO RELATÓRIO' in (linha.upper() for linha in linhas):
            resumos += 1
            continue
        if len(médicos) != 1 or len(períodos) != 1 or len(saldos) != 1 or not any(
                COLUNAS.search(linha) for linha in linhas):
            raise ValueError(f'Página {número}: não encontrei os campos de um demonstrativo individual da Promed.')
        médico = médicos[0]
        if médico.casefold() in nomes:
            raise ValueError('O relatório tem um nome repetido. Importe os demonstrativos individuais para conferir.')
        nomes.add(médico.casefold())
        posição_saldo, saldo = saldos[0]
        subtotal = re.compile(
            rf'^TOTAL\s+{re.escape(médico)}\s+({MOEDA_RELATÓRIO})\s+'
            rf'({MOEDA_RELATÓRIO})\s+({MOEDA_RELATÓRIO})$', re.I)
        valores = [m.groups() for linha in linhas[:posição_saldo] if (m := subtotal.fullmatch(linha))]
        if len(valores) != 1:
            raise ValueError(f'Página {número}: não consegui identificar com segurança o subtotal da coluna MÉDICO.')
        início, fim = períodos[0]
        if datetime.strptime(início, '%d/%m/%Y') > datetime.strptime(fim, '%d/%m/%Y'):
            raise ValueError(f'O período da página {número} é inválido.')
        páginas.append(Demonstrativo(médico, f'{início} a {fim}', valores[0][1], número, saldo))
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

        linhas, atual = [], ''
        for palavra in valor.split():
            proposta = f'{atual} {palavra}' if atual else palavra
            if largura_aproximada(proposta) <= largura:
                atual = proposta
                continue
            if atual:
                linhas.append(atual)
            while largura_aproximada(palavra) > largura:
                limite = 1
                while largura_aproximada(palavra[:limite + 1]) <= largura:
                    limite += 1
                linhas.append(palavra[:limite])
                palavra = palavra[limite:]
            atual = palavra
        if atual:
            linhas.append(atual)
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
    método = dados.get('forma', 'Pix')
    texto('VALOR RECEBIDO', 57, 619, fonte='H', tamanho=9, cor=cinza)
    bloco(método, 343, 611, 190, fonte='H', tamanho=10, cor=azul)
    texto(f"Pagamento em {data_br(dados['data'])}", 343, 575, tamanho=9, cor=cinza)
    texto(brl(dados['centavos']), 57, 584, fonte='H', tamanho=24, cor=azul)
    bloco(f"Período: {dados['periodo']}", 57, 562, 475, tamanho=9, cor=cinza)
    texto('Declaração de recebimento', 42, 513, fonte='H', tamanho=14)
    declaração = (
        f"Eu, {dados['medico']}, CPF {dados['cpf']}, declaro que recebi de {dados['clinica']}, "
        f"CNPJ {dados['cnpj']}, o valor de {brl(dados['centavos'])}, em "
        f"{data_br(dados['data'])}, no local {dados['cidade']}, pela forma de pagamento "
        f"{método}. O pagamento refere-se ao repasse de honorários do período de "
        f"{dados['periodo']}. Dou quitação ao valor recebido neste pagamento."
    )
    y = bloco(declaração, 42, 487, 512, tamanho=11)
    if dados['referencia_pix']:
        bloco(f"Referência do pagamento: {dados['referencia_pix']}", 42, y - 10, 512, tamanho=9, cor=cinza)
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
    pdf = '%PDF-1.7\n'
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


def mensagem(repasse, método='Gov.br'):
    if método not in MÉTODOS_ASSINATURA:
        raise ValueError('Escolha uma forma de assinatura.')
    if método == 'Certificado ICP-Brasil':
        instruções = (
            "Assine somente o recibo com seu certificado pessoal ICP-Brasil. "
            f"Se precisar de um programa, use o Assinador Serpro ({SERPRO}) e escolha Assinar PDF. "
            "Nas configurações, use o padrão PAdES ICP-Brasil."
        )
    else:
        instruções = (
            "No celular, abra diretamente o aplicativo gov.br e escolha Assinar documentos digitalmente. "
            "Use uma conta prata ou ouro e selecione somente o PDF do recibo. "
            f"Se preferir o navegador, o acesso oficial está em {ASSINADOR}, no botão Iniciar."
        )
    assunto = f"Repasse de honorários — {repasse['periodo']} — {repasse['clinica']}"
    corpo = (
        f"Olá, {repasse['medico']}.\n\n"
        f"Seguem o demonstrativo do período de {repasse['periodo']} e o recibo do pagamento "
        f"de {brl(repasse['centavos'])}, realizado em {data_br(repasse['data'])} ({repasse['forma']}).\n\n"
        f"{instruções}\n\n"
        "Salve o PDF assinado e responda a este e-mail com o arquivo anexado.\n\n"
        f"Obrigado,\n{repasse['clinica']}"
    )
    return assunto, corpo


class RascunhoAlterado(ValueError):
    def __init__(self):
        super().__init__('O rascunho foi alterado em outra janela. Reabra para continuar a partir da cópia guardada.')


def selo_rascunho(dados):
    return sha256(dados.encode('utf-8')).hexdigest()


class Repositorio:
    def __init__(self, caminho):
        caminho.parent.mkdir(parents=True, exist_ok=True)
        if os.name != 'nt':
            caminho.parent.chmod(0o700)
        self.caminho = caminho
        self.ao_salvar = lambda: None
        self.db = sqlite3.connect(caminho)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys = ON')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS repasse (
                id TEXT PRIMARY KEY, clinica TEXT NOT NULL, cnpj TEXT NOT NULL,
                medico TEXT NOT NULL, cpf TEXT NOT NULL, periodo TEXT NOT NULL,
                centavos INTEGER NOT NULL, data TEXT NOT NULL, cidade TEXT NOT NULL,
                referencia_pix TEXT NOT NULL, criado TEXT NOT NULL, enviado TEXT,
                forma TEXT NOT NULL DEFAULT 'Pix', total_relatorio TEXT NOT NULL DEFAULT '',
                total_medico_relatorio TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS perfil (
                chave TEXT PRIMARY KEY, valor BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS estado_backup (
                id INTEGER PRIMARY KEY CHECK(id=1), origem TEXT NOT NULL, revisão TEXT NOT NULL
            );
            INSERT OR IGNORE INTO estado_backup VALUES (1, lower(hex(randomblob(16))), lower(hex(randomblob(16))));
            CREATE TABLE IF NOT EXISTS rascunho (
                id INTEGER PRIMARY KEY CHECK(id=1), dados TEXT NOT NULL, demonstrativo BLOB NOT NULL, comprovante BLOB
            );
            CREATE TABLE IF NOT EXISTS documento (
                repasse TEXT REFERENCES repasse(id), tipo TEXT NOT NULL,
                nome TEXT NOT NULL, conteudo BLOB NOT NULL,
                PRIMARY KEY (repasse, tipo)
            );
        ''')

        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            colunas = {linha['name'] for linha in self.db.execute('PRAGMA table_info(repasse)')}
            if 'forma' not in colunas:
                self.db.execute("ALTER TABLE repasse ADD COLUMN forma TEXT NOT NULL DEFAULT 'Pix'")
            if 'total_relatorio' not in colunas:
                self.db.execute("ALTER TABLE repasse ADD COLUMN total_relatorio TEXT NOT NULL DEFAULT ''")
            if 'total_medico_relatorio' not in colunas:
                self.db.execute("ALTER TABLE repasse ADD COLUMN total_medico_relatorio TEXT NOT NULL DEFAULT ''")

            for tabela in ('repasse', 'perfil', 'documento', 'rascunho'):
                for operação in ('INSERT', 'UPDATE', 'DELETE'):
                    self.db.execute(
                        f"CREATE TRIGGER IF NOT EXISTS backup_{tabela}_{operação} "
                        f"AFTER {operação} ON {tabela} BEGIN "
                        "UPDATE estado_backup SET revisão=lower(hex(randomblob(16))) WHERE id=1; END"
                    )

    def tem_rascunho(self):
        return bool(self.db.execute('SELECT 1 FROM rascunho WHERE id=1').fetchone())

    def rascunho(self):
        item = self.db.execute('SELECT dados, demonstrativo, comprovante FROM rascunho WHERE id=1').fetchone()
        if item is not None:
            dados = json.loads(item['dados'])
            dados['selo'] = selo_rascunho(item['dados'])
            return dados, item['demonstrativo'], item['comprovante']

    def conferir_rascunho(self, esperado):
        # O selo inclui as mudanças do arquivo, mesmo quando o novo PDF tem o mesmo nome.
        self.db.execute('BEGIN IMMEDIATE')
        atual = self.db.execute('SELECT dados FROM rascunho WHERE id=1').fetchone()
        selo = selo_rascunho(atual['dados']) if atual else None
        if selo != esperado:
            raise RascunhoAlterado()

    def salvar_rascunho(self, dados, anexos=None, *, esperado=None):
        conteúdo = json.dumps({**dados, 'versão': uuid4().hex}, ensure_ascii=False)
        with self.db:
            self.conferir_rascunho(esperado)
            if anexos is None:
                if esperado is None:
                    raise RascunhoAlterado()
                self.db.execute('UPDATE rascunho SET dados=? WHERE id=1', (conteúdo,))
            else:
                self.db.execute(
                    'INSERT INTO rascunho VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET '
                    'dados=excluded.dados, demonstrativo=excluded.demonstrativo, comprovante=excluded.comprovante',
                    (conteúdo, *anexos),
                )
        self.ao_salvar()
        return selo_rascunho(conteúdo)

    def descartar_rascunho(self, esperado=None):
        with self.db:
            self.conferir_rascunho(esperado)
            self.db.execute('DELETE FROM rascunho WHERE id=1')
        self.ao_salvar()

    def perfil(self):
        return dict(self.db.execute('SELECT chave, valor FROM perfil'))

    def salvar_perfil(self, valores):
        with self.db:
            self.db.executemany(
                'INSERT INTO perfil(chave, valor) VALUES (?, ?) '
                'ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor', valores.items()
            )
        self.ao_salvar()

    def cadastrar(self, dados, demonstrativo, comprovante, logo=None, *, total_relatorio='', total_medico_relatorio='', concluir_rascunho=False, selo_esperado=None):
        dados = validar(dados)
        codigo = uuid4().hex[:12].upper()
        if isinstance(demonstrativo, bytes):
            if len(demonstrativo) > MAX_DOCUMENTO:
                raise ValueError('A página do demonstrativo excede o limite de 20 MB.')
            tipo_documento(demonstrativo)
        else:
            demonstrativo, _ = ler_documento(demonstrativo)
        recibo = gerar_recibo(dados, codigo, logo)
        if isinstance(comprovante, bytes):
            pix = comprovante, tipo_documento(comprovante, True)
        else:
            pix = ler_documento(comprovante, True) if comprovante else None
        dados.update(id=codigo, criado=datetime.now().isoformat(timespec='seconds'),
                     total_relatorio=total_relatorio, total_medico_relatorio=total_medico_relatorio)
        colunas = ', '.join(dados)
        valores = ', '.join(':' + chave for chave in dados)
        with self.db:
            if concluir_rascunho:
                self.conferir_rascunho(selo_esperado)
            self.db.execute(f'INSERT INTO repasse ({colunas}) VALUES ({valores})', dados)
            self._guardar(codigo, 'demonstrativo', 'demonstrativo.pdf', demonstrativo)
            self._guardar(codigo, 'recibo', 'recibo-para-assinar.pdf', recibo)
            if pix:
                self._guardar(codigo, 'pix', 'comprovante' + pix[1], pix[0])
            if concluir_rascunho:
                self.db.execute('DELETE FROM rascunho WHERE id=1')
        self.ao_salvar()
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
        nome = 'comprovante' + extensão if tipo == 'pix' else 'recibo-assinado.pdf'
        with self.db:
            self._guardar(codigo, tipo, nome, conteudo)
        self.ao_salvar()

    def listar(self, intervalo=None):
        filtro = 'WHERE r.data BETWEEN ? AND ?' if intervalo else ''
        valores = tuple(data.isoformat() for data in intervalo) if intervalo else ()
        ordem = 'r.data DESC, r.criado DESC' if intervalo else 'r.criado DESC'
        return self.db.execute(f'''
            SELECT r.*, EXISTS(SELECT 1 FROM documento d WHERE d.repasse=r.id AND d.tipo='assinado') assinado
            FROM repasse r {filtro} ORDER BY {ordem}, r.id DESC
        ''', valores).fetchall()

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
        self.ao_salvar()

    def exportar_envio(self, codigo, destino, método='Gov.br'):
        pasta = Path(destino) / ('Envio-' + codigo + '-' + uuid4().hex[:6])
        with TemporaryDirectory(prefix='.repasses-', dir=destino) as temporária:
            preparo = Path(temporária) / 'arquivos'
            preparo.mkdir(mode=0o700)
            for tipo in ('demonstrativo', 'recibo'):
                arquivo = self.documento(codigo, tipo)
                (preparo / arquivo['nome']).write_bytes(arquivo['conteudo'])
            assunto, corpo = mensagem(self.repasse(codigo), método)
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


class CopiasAutomaticas:
    """Cópias locais verificadas e replicação para um destino escolhido."""

    def __init__(self, banco):
        self.banco = banco
        self.pasta = banco.parent / 'Backups'
        self.configuração = banco.parent / 'backup-destino.txt'

    def destino(self):
        try:
            caminho = self.configuração.read_text(encoding='utf-8').strip()
        except FileNotFoundError:
            return None
        return Path(caminho) if caminho else None

    def configurar(self, destino):
        with TemporaryDirectory(dir=self.banco.parent) as temporária:
            arquivo = Path(temporária) / 'backup-destino.txt'
            arquivo.write_text(str(destino.resolve()) if destino else '', encoding='utf-8')
            arquivo.replace(self.configuração)

    @staticmethod
    def cópias(pasta, origem):
        formato = re.compile(
            rf'repasses-auto-{origem}-(\d{{8}}-\d{{12}}[a-f0-9]{{6}})-([a-f0-9]{{32}})\.sqlite3'
        )
        return sorted(
            (arquivo for arquivo in pasta.glob(f'repasses-auto-{origem}-*.sqlite3')
             if formato.fullmatch(arquivo.name) and arquivo.is_file()),
            reverse=True,
        )

    @staticmethod
    def manter_última_do_dia(cópias, atual):
        prefixo_dia = atual.name.split('-', 4)[:4]
        do_dia = [p for p in cópias if p.name.split('-', 4)[:4] == prefixo_dia]
        for anterior in do_dia[1:]:
            try:
                anterior.unlink(missing_ok=True)
            except OSError:
                # A cópia nova continua disponível se uma anterior estiver em uso.
                pass

    def criar_local(self, forçar=False):
        self.pasta.mkdir(mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(self.banco.resolve().as_uri() + '?mode=ro', uri=True)) as fonte:
            origem, revisão = fonte.execute('SELECT origem, revisão FROM estado_backup').fetchone()
            anteriores = self.cópias(self.pasta, origem)
            data = datetime.now()
            if not forçar and anteriores and anteriores[0].name.endswith(f'-{revisão}.sqlite3'):
                return origem, anteriores[0]
            with TemporaryDirectory(prefix='.copia-', dir=self.pasta) as temporária:
                parcial = Path(temporária) / 'backup.sqlite3'
                with closing(sqlite3.connect(parcial)) as réplica:
                    fonte.backup(réplica, pages=256)
                    if réplica.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                        raise OSError('A cópia não passou na verificação do banco de dados.')
                    origem_copiada, revisão_copiada = réplica.execute(
                        'SELECT origem, revisão FROM estado_backup'
                    ).fetchone()
                    if origem_copiada != origem:
                        raise OSError('A origem da cópia foi alterada. Tente novamente.')
                if os.name != 'nt':
                    parcial.chmod(0o600)
                instante = data.strftime('%Y%m%d-%H%M%S%f') + uuid4().hex[:6]
                cópia = self.pasta / f'repasses-auto-{origem}-{instante}-{revisão_copiada}.sqlite3'
                parcial.replace(cópia)
        self.manter_última_do_dia(self.cópias(self.pasta, origem), cópia)
        return origem, cópia

    def replicar(self, destino, origem, local):
        if not destino.is_dir():
            raise OSError('A pasta extra está indisponível.')
        if destino.resolve() == self.pasta.resolve():
            return local
        alvo = destino / local.name
        if not alvo.is_file() or alvo.stat().st_size != local.stat().st_size:
            with TemporaryDirectory(prefix='.copia-repasses-', dir=destino) as temporária:
                parcial = Path(temporária) / local.name
                with local.open('rb') as entrada, parcial.open('wb') as saída:
                    copyfileobj(entrada, saída)
                    saída.flush()
                    os.fsync(saída.fileno())
                if os.name != 'nt':
                    parcial.chmod(0o600)
                parcial.replace(alvo)
        self.manter_última_do_dia(self.cópias(destino, origem), alvo)
        return alvo

    def executar(self, forçar=False):
        origem, local = self.criar_local(forçar)
        try:
            destino = self.destino()
            extra = self.replicar(destino, origem, local) if destino else None
        except OSError as erro:
            return local, None, str(erro)
        return local, extra, ''


def linha_status(repasse):
    if repasse['assinado']:
        return 'Recibo arquivado'
    if repasse['enviado']:
        return 'Aguardando assinatura'
    return 'Pronto para envio'


def tema(raiz):
    raiz.configure(background=PALETA['fundo'])
    família = 'Segoe UI' if os.name == 'nt' else 'TkDefaultFont'
    estilo = ttk.Style(raiz)
    estilo.theme_use('clam')
    estilo.configure('.', font=(família, 10))
    estilo.configure('TFrame', background=PALETA['fundo'])
    estilo.configure('Card.TFrame', background=PALETA['branco'])
    estilo.configure('Side.TFrame', background=PALETA['marinho'])
    estilo.configure('TLabel', background=PALETA['fundo'], foreground=PALETA['texto'])
    for nome, fundo, cor, fonte in (
        ('Hero', 'fundo', 'texto', (família, 27, 'bold')),
        ('Brand', 'branco', 'texto', (família, 13, 'bold')),
        ('Metric', 'branco', 'texto', (família, 20, 'bold')),
        ('StepText', 'fundo', 'suave', (família, 10, 'bold')),
        ('StepFocus', 'tinta', 'azul', (família, 10, 'bold')),
        ('Section', 'branco', 'texto', (família, 14, 'bold')),
        ('Card', 'branco', 'texto', (família, 10)),
        ('Quiet', 'branco', 'suave', (família, 10)),
        ('Hint', 'fundo', 'suave', (família, 10)),
        ('Total', 'branco', 'azul', (família, 23, 'bold')),
        ('Error', 'branco', 'erro', (família, 10)),
        ('Step', 'marinho', 'branco', (família, 10)),
        ('ActiveStep', 'marinho', 'branco', (família, 11, 'bold')),
    ):
        estilo.configure(nome+'.TLabel', background=PALETA[fundo], foreground=PALETA[cor], font=fonte)
    estilo.configure('Treeview', rowheight=38, fieldbackground=PALETA['branco'],
                     foreground=PALETA['texto'], borderwidth=0, background=PALETA['branco'])
    estilo.configure('Treeview.Heading', padding=(7, 9), background=PALETA['fundo'],
                     foreground=PALETA['texto'], relief='flat')
    estilo.map('Treeview', background=[('selected', PALETA['azul'])],
               foreground=[('selected', PALETA['branco'])])
    estilo.configure('TButton', background=PALETA['branco'], foreground=PALETA['texto'],
                     bordercolor=PALETA['borda'], padding=(14, 8), relief='flat')
    estilo.map('TButton', background=[('active', PALETA['tinta'])])
    estilo.configure('Small.TButton', padding=(7, 4))
    estilo.configure('Primary.TButton', background=PALETA['azul'], foreground=PALETA['branco'],
                     bordercolor=PALETA['azul'], padding=(16, 9))
    estilo.map('Primary.TButton',
               background=[('disabled', '#CBD5F2'), ('active', '#18399F')],
               foreground=[('disabled', '#3D4F7F')])
    estilo.configure('Side.TButton', background=PALETA['marinho'], foreground=PALETA['branco'],
                     bordercolor=PALETA['marinho'])
    estilo.map('Side.TButton', background=[('active', '#24365D')])
    for campo in ('TEntry', 'TCombobox'):
        estilo.configure(campo, padding=7, fieldbackground=PALETA['branco'],
                         foreground=PALETA['texto'], bordercolor=PALETA['borda'])
        estilo.configure(f'Invalid.{campo}', padding=7, fieldbackground='#FFF5F5',
                         foreground=PALETA['texto'], bordercolor=PALETA['erro'])


    estilo.configure('Central.TFrame', background=CENTRAL['fundo'])
    estilo.configure('Central.Nav.TFrame', background=CENTRAL['nav'])
    estilo.configure('Central.Card.TFrame', background=CENTRAL['painel'])
    for nome, fundo, cor, tipo, negrito in (
        ('Brand', 'nav', 'texto', 12, True), ('NavFocus', 'seleção', 'azul', 10, True),
        ('NavQuiet', 'nav', 'suave', 9, False), ('Hero', 'fundo', 'texto', 25, True),
        ('Hint', 'fundo', 'suave', 10, False), ('Section', 'painel', 'texto', 14, True),
        ('Metric', 'painel', 'texto', 18, True), ('Quiet', 'painel', 'suave', 9, False),
        ('Card', 'painel', 'texto', 10, False), ('Tag', 'seleção', 'azul', 9, True),
        ('Error', 'painel', 'erro', 10, False),
    ):
        estilo.configure(f'Central.{nome}.TLabel', background=CENTRAL[fundo],
                         foreground=CENTRAL[cor], font=(família, tipo, 'bold' if negrito else 'normal'))
    for nome, fundo, cor, preenchimento in (
        ('Central.TButton', 'seleção', 'texto', (9, 5)),
        ('Central.Small.TButton', 'painel', 'azul', (5, 4)),
        ('Central.Nav.TButton', 'nav', 'texto', (6, 6)),
        ('Central.Primary.TButton', 'azul', 'marinho', (12, 7)),
    ):
        estilo.configure(nome, background=CENTRAL[fundo], foreground=CENTRAL[cor],
                         bordercolor=CENTRAL['borda'], padding=preenchimento, focuscolor=CENTRAL['azul'])
        estilo.map(nome, background=[('disabled', CENTRAL['nav']),
                                     ('active', '#BCD0FF' if nome == 'Central.Primary.TButton' else '#354B70')],
                   foreground=[('disabled', CENTRAL['suave'])])
    estilo.configure('Central.TEntry', fieldbackground=CENTRAL['nav'], foreground=CENTRAL['texto'],
                     insertcolor=CENTRAL['texto'], bordercolor=CENTRAL['borda'])
    estilo.configure('Central.TRadiobutton', background=CENTRAL['painel'], foreground=CENTRAL['suave'],
                     indicatorbackground=CENTRAL['nav'], indicatorforeground=CENTRAL['azul'], padding=(2, 3))
    estilo.map('Central.TRadiobutton', foreground=[('selected', CENTRAL['azul'])],
               background=[('active', CENTRAL['seleção'])])
    estilo.configure('Central.Treeview', fieldbackground=CENTRAL['painel'], background=CENTRAL['painel'],
                     foreground=CENTRAL['texto'], bordercolor=CENTRAL['borda'], rowheight=33)
    estilo.configure('Central.Treeview.Heading', background=CENTRAL['seleção'], foreground=CENTRAL['texto'],
                     padding=(4, 6))
    estilo.map('Central.Treeview', background=[('selected', CENTRAL['seleção'])],
               foreground=[('selected', CENTRAL['texto'])])
    estilo.map('Central.Treeview.Heading', background=[('active', CENTRAL['seleção'])])
    estilo.configure('Central.Vertical.TScrollbar', background=CENTRAL['seleção'], troughcolor=CENTRAL['painel'],
                     bordercolor=CENTRAL['borda'], arrowcolor=CENTRAL['suave'])


class Aplicativo:
    def __init__(self, raiz, repositorio):
        self.raiz = raiz
        self.repo = repositorio
        self.copias = CopiasAutomaticas(repositorio.caminho)
        self.resultado_cópia = Queue()
        self.copia_ativa = self.copia_pendente = self.copia_forçada = False
        self.fechando = self.falha_local = False
        self.assistente = None
        self.próxima_cópia = time.monotonic()
        self.status_backup = tk.StringVar(raiz, value='Preparando o backup automático…')
        self.resumo_backup = tk.StringVar(raiz, value='Backup em preparação')
        self.detalhe_backup = tk.StringVar(raiz)
        self.repo.ao_salvar = self.agendar_backup
        raiz.protocol('WM_DELETE_WINDOW', self.fechar)
        versão = os.environ.get('REPASSES_VERSAO_LOCAL', '')
        raiz.title(' '.join(filter(None, ('Repasses da clínica', versão))))
        raiz.geometry('1280x800')
        raiz.minsize(980, 710)
        tema(raiz)
        raiz.configure(background=CENTRAL['fundo'])
        self.mês = date.today().replace(day=1)
        self.intervalo = None

        barra = ttk.Frame(raiz, style='Central.Nav.TFrame', padding=(15, 19), width=183)
        barra.pack(side='left', fill='y')
        barra.pack_propagate(False)
        self.marca = tk.Label(barra, text='P', font=('TkDefaultFont', 17, 'bold'), width=2,
                              background=CENTRAL['azul'], foreground=CENTRAL['marinho'])
        self.marca.pack(anchor='w')
        self.título = ttk.Label(barra, text='Repasses da clínica', style='Central.Brand.TLabel',
                                wraplength=151, justify='left')
        self.título.pack(anchor='w', pady=(8, 22))
        ttk.Label(barra, text='Repasses', style='Central.NavFocus.TLabel',
                  padding=(9, 8)).pack(fill='x', pady=(0, 5))
        ttk.Button(barra, text='Identidade da clínica', style='Central.Nav.TButton',
                   command=self.editar_perfil).pack(fill='x', pady=2)
        ttk.Button(barra, text='Dados e backup', style='Central.Nav.TButton',
                   command=self.dados_e_backup).pack(fill='x', pady=2)
        ttk.Label(barra, text=versão, style='Central.NavQuiet.TLabel').pack(side='bottom', anchor='w')

        base = ttk.Frame(raiz, padding=(19, 15), style='Central.TFrame')
        base.pack(fill='both', expand=True)
        topo = ttk.Frame(base, style='Central.TFrame')
        topo.pack(fill='x', pady=(0, 12))
        título = ttk.Frame(topo, style='Central.TFrame')
        título.pack(side='left')
        ttk.Label(título, text='Central de repasses', style='Central.Hero.TLabel').pack(anchor='w')
        ttk.Label(título, text='Consulte pagamentos e acompanhe a devolução dos recibos.',
                  style='Central.Hint.TLabel').pack(anchor='w')
        self.botão_recibo = ttk.Button(topo, text='Novo recibo', command=self.novo,
                                      style='Central.Primary.TButton')
        self.botão_recibo.pack(side='right', anchor='n', pady=(5, 0))

        período = ttk.Frame(base, style='Central.Card.TFrame', padding=(10, 8))
        período.pack(fill='x', pady=(0, 10))
        self.anterior_mês = ttk.Button(período, text='‹', width=3, style='Central.TButton',
                                      command=lambda: self.navegar_mês(-1))
        self.anterior_mês.pack(side='left')
        descrições = ttk.Frame(período, style='Central.Card.TFrame')
        descrições.pack(side='left', padx=9)
        self.rótulo_período = ttk.Label(descrições, style='Central.Section.TLabel')
        self.rótulo_período.pack(anchor='w')
        self.rótulo_datas = ttk.Label(descrições, style='Central.Quiet.TLabel')
        self.rótulo_datas.pack(anchor='w')
        self.próximo_mês = ttk.Button(período, text='›', width=3, style='Central.TButton',
                                     command=lambda: self.navegar_mês(1))
        self.próximo_mês.pack(side='left')
        self.mês_em_andamento = ttk.Label(período, text='Mês em andamento', style='Central.Tag.TLabel',
                                          padding=(7, 4))
        ttk.Button(período, text='Datas específicas', style='Central.TButton',
                   command=self.consultar_datas).pack(side='right')
        ttk.Button(período, text='Mês atual', style='Central.TButton',
                   command=self.ir_ao_mês_atual).pack(side='right', padx=6)

        painéis = ttk.Frame(base, style='Central.TFrame')
        painéis.pack(fill='x', pady=(0, 10))
        self.indicadores = {}
        for índice, (situação, rótulo) in enumerate(zip(SITUACOES,
                ('Prontos para envio', 'Aguardando assinatura', 'Arquivados no período'))):
            painéis.columnconfigure(índice, weight=1, uniform='indicador')
            cartão = ttk.Frame(painéis, style='Central.Card.TFrame', padding=(10, 5))
            cartão.grid(row=0, column=índice, sticky='ew', padx=(0, 7 if índice < 2 else 0))
            ttk.Label(cartão, text=rótulo, style='Central.Quiet.TLabel').pack(anchor='w')
            valor = ttk.Label(cartão, style='Central.Metric.TLabel')
            valor.pack(anchor='w')
            self.indicadores[situação] = valor

        self.rodapé = ttk.Frame(base, style='Central.TFrame')
        self.rodapé.pack(fill='x', side='bottom', pady=(7, 0))
        self.aviso = ttk.Label(self.rodapé, text='Histórico armazenado neste computador.',
                               style='Central.Hint.TLabel', wraplength=560)
        self.aviso.pack(side='left', anchor='w')
        ttk.Label(self.rodapé, textvariable=self.resumo_backup, style='Central.Hint.TLabel').pack(side='right')

        corpo = ttk.Frame(base, style='Central.TFrame')
        corpo.pack(fill='both', expand=True)
        corpo.columnconfigure(0, weight=7, minsize=416)
        corpo.columnconfigure(1, weight=4, minsize=294)
        corpo.rowconfigure(0, weight=1)
        lista = ttk.Frame(corpo, style='Central.Card.TFrame', padding=11)
        lista.grid(row=0, column=0, sticky='nsew', padx=(0, 7))
        ttk.Label(lista, text='Recibos do período', style='Central.Section.TLabel').pack(anchor='w')
        self.busca = tk.StringVar(raiz)
        self.filtro = tk.StringVar(raiz, value='Todas as situações')
        busca = ttk.Frame(lista, style='Central.Card.TFrame')
        busca.pack(fill='x', pady=(7, 4))
        ttk.Label(busca, text='Buscar médico ou recibo', style='Central.Quiet.TLabel').pack(side='left')
        ttk.Entry(busca, textvariable=self.busca, style='Central.TEntry').pack(side='left', fill='x',
                                                                                expand=True, padx=(7, 0))
        filtros = ttk.Frame(lista, style='Central.Card.TFrame')
        filtros.pack(fill='x', pady=(3, 6))
        for situação, legenda in zip(('Todas as situações', *SITUACOES),
                                     ('Todos', 'Prontos', 'Aguardando assinatura', 'Arquivados')):
            ttk.Radiobutton(filtros, text=legenda, value=situação, variable=self.filtro,
                            style='Central.TRadiobutton').pack(side='left', padx=(0, 3))

        self.vazio = ttk.Label(lista, style='Central.Quiet.TLabel')
        self.vazio.pack(fill='x', side='bottom', pady=(6, 0))
        tabela = ttk.Frame(lista, style='Central.Card.TFrame')
        tabela.pack(fill='both', expand=True)
        colunas = ('medico', 'data', 'valor', 'situação')
        self.lista = ttk.Treeview(tabela, columns=colunas, show='headings', selectmode='browse',
                                  height=3, style='Central.Treeview')
        for chave, rótulo, largura, mínima in (
            ('medico', 'Médico', 173, 88), ('data', 'Pagamento', 92, 75),
            ('valor', 'Valor pago', 87, 67), ('situação', 'Situação', 153, 132),
        ):
            self.lista.heading(chave, text=rótulo)
            self.lista.column(chave, width=largura, minwidth=mínima,
                              stretch=True, anchor='e' if chave == 'valor' else 'w')
        barra_lista = ttk.Scrollbar(tabela, orient='vertical', command=self.lista.yview,
                                     style='Central.Vertical.TScrollbar')
        self.lista.configure(yscrollcommand=barra_lista.set)
        barra_lista.pack(side='right', fill='y')
        self.lista.pack(side='left', fill='both', expand=True)
        self.lista.bind('<<TreeviewSelect>>', self.atualizar_detalhe)

        self.detalhe = ttk.Frame(corpo, style='Central.Card.TFrame', padding=(12, 10))
        self.detalhe.grid(row=0, column=1, sticky='nsew')
        self.detalhe.columnconfigure(0, weight=1)
        self.info = ttk.Label(self.detalhe, text='Selecione um recibo para ver os documentos.',
                              style='Central.Quiet.TLabel', wraplength=275)
        self.info.grid(row=0, column=0, columnspan=3, sticky='ew', pady=(0, 3))
        self.médico_detalhe = ttk.Label(self.detalhe, style='Central.Section.TLabel', wraplength=270)
        self.médico_detalhe.grid(row=1, column=0, columnspan=3, sticky='w')
        self.pagamento_detalhe = ttk.Label(self.detalhe, style='Central.Quiet.TLabel', wraplength=270)
        self.pagamento_detalhe.grid(row=2, column=0, columnspan=3, sticky='w', pady=(2, 5))
        self.linhas = {}
        for linha, (tipo, (rótulo, _)) in enumerate(DOCUMENTOS.items(), 3):
            etiqueta = ttk.Label(self.detalhe, text=rótulo, style='Central.Card.TLabel', wraplength=215)
            etiqueta.grid(row=linha, column=0, sticky='w', pady=1)
            salvar = ttk.Button(self.detalhe, text='Salvar cópia', style='Central.Small.TButton',
                                command=lambda chave=tipo: self.salvar_cópia(chave))
            salvar.grid(row=linha, column=1, sticky='ew', padx=(5, 0), pady=1)
            anexar = None
            if tipo == 'pix':
                anexar = ttk.Button(self.detalhe, text='Anexar', style='Central.Small.TButton',
                                    command=lambda: self.anexar('pix'))
                anexar.grid(row=linha, column=2, sticky='ew', padx=(4, 0), pady=1)
            self.linhas[tipo] = etiqueta, salvar, anexar
        self.anexar_assinado = ttk.Button(self.detalhe, text='Anexar PDF assinado',
                                           style='Central.Primary.TButton',
                                           command=lambda: self.anexar('assinado'))
        self.anexar_assinado.grid(row=7, column=0, columnspan=3, sticky='ew', pady=(7, 4))
        self.ações_envio = ttk.Frame(self.detalhe, style='Central.Card.TFrame')
        self.ações_envio.grid(row=8, column=0, columnspan=3, sticky='ew')
        self.preparar = ttk.Button(self.ações_envio, text='Preparar envio', style='Central.Small.TButton',
                                   command=self.preparar_envio)
        self.preparar.pack(side='left')
        self.marcar = ttk.Button(self.ações_envio, text='Marcar como enviado', style='Central.Small.TButton',
                                  command=self.marcar_enviado)
        self.marcar.pack(side='left', padx=5)
        self.validar_assinado = ttk.Button(self.detalhe, text='Validar assinatura no ITI',
                                            style='Central.Small.TButton', command=self.abrir_validador)
        self.validar_assinado.grid(row=9, column=0, sticky='w', pady=(4, 0))

        self.busca.trace_add('write', self.filtrar)
        self.filtro.trace_add('write', self.filtrar)
        self.atualizar_atalho_rascunho()
        self.recarregar()
        self.aplicar_perfil()
        self.raiz.after(100, self.acompanhar_backup)

    def período_ativo(self):
        return self.intervalo or limites_mês(self.mês)

    def ir_ao_mês_atual(self):
        self.mês = date.today().replace(day=1)
        self.intervalo = None
        self.recarregar()

    def navegar_mês(self, passos):
        referência = self.intervalo[0] if self.intervalo else self.mês
        índice = referência.year * 12 + referência.month - 1 + passos
        ano, mês = divmod(índice, 12)
        if not 1 <= ano <= 9999:
            return
        escolhido = date(ano, mês + 1, 1)
        atual = date.today().replace(day=1)
        if escolhido <= atual or (self.intervalo and passos < 0):
            self.mês, self.intervalo = min(escolhido, atual), None
            self.recarregar()

    def atualizar_período(self):
        início, fim = self.período_ativo()
        atual = date.today().replace(day=1)
        if self.intervalo:
            self.rótulo_período.configure(text=f'{início:%d/%m/%Y} a {fim:%d/%m/%Y}')
            descrição = 'Intervalo personalizado · por data do pagamento'
        else:
            self.rótulo_período.configure(text=f'{MESES[início.month - 1]} de {início.year}')
            descrição = f'1 a {fim.day} de {MESES[início.month - 1].lower()} · por data do pagamento'
        self.rótulo_datas.configure(text=descrição)
        self.anterior_mês.configure(state='disabled' if início.year == 1 and início.month == 1 else 'normal')
        self.próximo_mês.configure(state='normal' if início.replace(day=1) < atual else 'disabled')
        if not self.intervalo and self.mês == atual:
            self.mês_em_andamento.pack(side='left', padx=6, after=self.próximo_mês)
        else:
            self.mês_em_andamento.pack_forget()

    def consultar_datas(self):
        janela = self.janela('Consultar por datas específicas')
        janela.configure(background=CENTRAL['fundo'])
        área = ttk.Frame(janela, style='Central.Card.TFrame', padding=20)
        área.pack(fill='both', expand=True)
        ttk.Label(área, text='Consultar por datas específicas', style='Central.Section.TLabel').pack(anchor='w')
        ttk.Label(área, text='O intervalo usa a data em que o pagamento foi feito.',
                  style='Central.Quiet.TLabel').pack(anchor='w', pady=(5, 13))
        campos = ttk.Frame(área, style='Central.Card.TFrame')
        campos.pack(fill='x')
        entradas = []
        for coluna, (rótulo, valor) in enumerate(zip(('Data inicial', 'Data final'), self.período_ativo())):
            ttk.Label(campos, text=rótulo, style='Central.Card.TLabel').grid(
                row=0, column=coluna, sticky='w', padx=(0, 8))
            campo = ttk.Entry(campos, width=17, style='Central.TEntry')
            campo.insert(0, valor.strftime('%d/%m/%Y'))
            campo.grid(row=1, column=coluna, sticky='ew', padx=(0, 8), pady=(4, 7))
            entradas.append(campo)
        ttk.Label(área, text='Formato DD/MM/AAAA', style='Central.Quiet.TLabel').pack(anchor='w')
        erro = ttk.Label(área, style='Central.Error.TLabel', wraplength=350)
        erro.pack(anchor='w')
        botões = ttk.Frame(área, style='Central.Card.TFrame')
        botões.pack(fill='x', pady=(12, 0))

        def aplicar(_evento=None):
            try:
                intervalo = intervalo_datas(*(campo.get() for campo in entradas))
            except ValueError as falha:
                erro.configure(text=str(falha))
                return
            self.intervalo = intervalo
            janela.destroy()
            self.recarregar()

        ttk.Button(botões, text='Cancelar', style='Central.TButton', command=janela.destroy).pack(side='left')
        ttk.Button(botões, text='Aplicar período', style='Central.Primary.TButton', command=aplicar).pack(side='right')
        janela.bind('<Return>', aplicar)
        janela.bind('<Escape>', lambda _: janela.destroy())
        entradas[0].focus_set()

    def exibir_registro(self, código, situação=None):
        registro = self.repo.repasse(código)
        if registro is None:
            self.recarregar()
            return
        pagamento = date.fromisoformat(registro['data'])
        início, fim = self.período_ativo()
        if not início <= pagamento <= fim:
            self.mês, self.intervalo = pagamento.replace(day=1), None
        if situação and self.filtro.get() not in ('Todas as situações', situação):
            self.filtro.set(situação)
        self.recarregar(código)

    def filtrar(self, *_):
        self.recarregar(self.selecionado())

    def atualizar_atalho_rascunho(self):
        self.botão_recibo.configure(text='Continuar rascunho' if self.repo.tem_rascunho() else 'Novo recibo')

    def novo(self):
        self.assistente = AssistenteRecibo(self)

    def aplicar_perfil(self):
        self.perfil = self.repo.perfil()
        self.imagem_logo = None
        self.logo_recibo = None
        self.marca.configure(image='', text='P', width=2, background=CENTRAL['azul'])
        if self.perfil.get('logo'):
            imagem = tk.PhotoImage(master=self.raiz, data=self.perfil['logo'], format='png')
            tamanho = max(imagem.width(), imagem.height())
            self.imagem_logo = imagem.subsample(max(1, (tamanho + 59) // 60))
            self.logo_recibo = logo_rgb(imagem.subsample(max(1, (tamanho + 460) // 461)))
            self.marca.configure(image=self.imagem_logo, text='', width=0, background=PALETA['branco'])
        nome = self.perfil.get('clinica')
        self.título.configure(text='Repasses da clínica' if not nome else nome)

    def editar_perfil(self):
        janela = self.janela('Identidade da clínica')
        quadro = ttk.Frame(janela, padding=18)
        quadro.pack(fill='both', expand=True)
        dados = {}
        for linha, (chave, título) in enumerate((DADOS_RECIBO[2], DADOS_RECIBO[3], DADOS_RECIBO[-1])):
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

    def selecionado(self):
        seleção = self.lista.selection()
        return seleção[0] if seleção else None

    def recarregar(self, codigo=None):
        self.atualizar_período()
        for item in self.lista.get_children():
            self.lista.delete(item)
        consulta = self.busca.get().strip().casefold()
        filtro = self.filtro.get()
        contagens = dict.fromkeys(SITUACOES, 0)
        for repasse in self.repo.listar(self.período_ativo()):
            situação = linha_status(repasse)
            contagens[situação] += 1
            índice = f"{repasse['medico']} {repasse['periodo']} {repasse['id']}".casefold()
            if consulta not in índice or (filtro != 'Todas as situações' and situação != filtro):
                continue
            self.lista.insert('', 'end', iid=repasse['id'], values=(
                repasse['medico'], data_br(repasse['data']), brl(repasse['centavos']), situação
            ))
        for situação, total in contagens.items():
            self.indicadores[situação].configure(text=str(total))
        itens = self.lista.get_children()
        if itens:
            seleção = codigo if codigo and self.lista.exists(codigo) else itens[0]
            self.lista.selection_set(seleção)
            self.lista.see(seleção)
        total = len(itens)
        self.vazio.configure(text=f'{total} recibo(s) nesta visualização.' if total else
                                  'Nenhum recibo neste período com os filtros selecionados.')
        self.atualizar_detalhe()

    def atualizar_detalhe(self, _evento=None):
        codigo = self.selecionado()
        registro = self.repo.repasse(codigo) if codigo else None
        arquivos = self.repo.arquivos(codigo) if registro else {}
        if registro:
            situação = linha_status({'enviado': registro['enviado'], 'assinado': 'assinado' in arquivos})
            self.info.configure(text=f"Recibo {codigo} · {situação}")
            self.médico_detalhe.configure(text=registro['medico'])
            self.pagamento_detalhe.configure(text=f"{brl(registro['centavos'])} · {registro['forma']}"
                                                   f"\nPago em {data_br(registro['data'])}")
        else:
            self.info.configure(text='Selecione um recibo para ver os documentos.')
            self.médico_detalhe.configure(text='')
            self.pagamento_detalhe.configure(text='')
        for tipo, (etiqueta, salvar, anexar) in self.linhas.items():
            presente = tipo in arquivos
            etiqueta.configure(text=DOCUMENTOS[tipo][0] + (' · arquivado' if presente else ''))
            salvar.configure(state='normal' if presente else 'disabled')
            if anexar:
                anexar.configure(state='normal' if registro else 'disabled',
                                 text='Substituir' if presente else 'Anexar')
        assinado = 'assinado' in arquivos
        self.anexar_assinado.configure(state='normal' if registro else 'disabled',
                                       text='Substituir PDF assinado' if assinado else 'Anexar PDF assinado')
        self.validar_assinado.configure(state='normal' if assinado else 'disabled')
        self.preparar.configure(state='normal' if registro else 'disabled')
        self.marcar.configure(state='normal' if registro and not registro['enviado'] and not assinado else 'disabled')

    def janela(self, título):
        janela = tk.Toplevel(self.raiz)
        janela.title(título)
        janela.transient(self.raiz)
        janela.grab_set()
        return janela

    def preparar_envio(self):
        codigo = self.selecionado()
        repasse = self.repo.repasse(codigo)
        janela = self.janela('Preparar e-mail do repasse')
        quadro = ttk.Frame(janela, padding=18)
        quadro.pack(fill='both', expand=True)
        ttk.Label(quadro, text='E-mail ao médico', style='Section.TLabel').pack(anchor='w')
        ttk.Label(quadro, text='Salve os dois PDFs, copie a mensagem e envie pelo e-mail da clínica.',
                  wraplength=525).pack(anchor='w', pady=(4, 10))
        assinatura = tk.StringVar(janela, value=MÉTODOS_ASSINATURA[0])
        seleção = ttk.Frame(quadro)
        seleção.pack(fill='x', pady=(0, 8))
        ttk.Label(seleção, text='Como o médico vai assinar').pack(side='left')
        opções = ttk.Combobox(seleção, textvariable=assinatura, values=MÉTODOS_ASSINATURA,
                              state='readonly', width=25)
        opções.pack(side='left', padx=8)
        texto = tk.Text(quadro, wrap='word', width=72, height=15, font='TkDefaultFont', padx=8, pady=8)
        texto.pack(fill='both', expand=True)

        def atualizar_prévia(_evento=None):
            assunto, corpo = mensagem(repasse, assinatura.get())
            texto.configure(state='normal')
            texto.delete('1.0', 'end')
            texto.insert('1.0', f'Assunto: {assunto}\n\n{corpo}')
            texto.configure(state='disabled')

        opções.bind('<<ComboboxSelected>>', atualizar_prévia)
        atualizar_prévia()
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
                pasta = self.repo.exportar_envio(codigo, destino, assinatura.get())
                aviso.configure(text=f'Arquivos para envio em {pasta}')
            except OSError as erro:
                messagebox.showerror('Falha ao salvar os arquivos', str(erro), parent=janela)

        ttk.Button(ações, text='Salvar arquivos para envio', command=exportar).pack(side='left')
        links = ttk.Frame(quadro)
        links.pack(anchor='w', pady=(8, 0))
        ttk.Button(ações, text='Copiar assunto',
                   command=lambda: copiar(mensagem(repasse, assinatura.get())[0], 'Assunto')).pack(side='left', padx=6)
        ttk.Button(ações, text='Copiar mensagem',
                   command=lambda: copiar(mensagem(repasse, assinatura.get())[1], 'Texto')).pack(side='left')
        ttk.Button(links, text='Serviço oficial Gov.br', command=self.abrir_assinador).pack(side='left')
        ttk.Button(links, text='Assinador Serpro', command=self.abrir_serpro).pack(side='left', padx=6)

    def marcar_enviado(self):
        codigo = self.selecionado()
        if messagebox.askyesno('Confirmar envio', 'O e-mail com os dois PDFs já foi enviado?', parent=self.raiz):
            try:
                self.repo.registrar_envio(codigo)
                self.exibir_registro(codigo, 'Aguardando assinatura')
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
            self.exibir_registro(codigo, 'Recibo arquivado' if tipo == 'assinado' else None)
            self.aviso.configure(text='Recibo arquivado. Confira a assinatura no ITI.' if tipo == 'assinado'
                                 else 'Comprovante do pagamento arquivado.')
        except (OSError, ValueError, sqlite3.Error) as erro:
            messagebox.showerror('Falha ao anexar o documento', str(erro), parent=self.raiz)

    def agendar_backup(self, forçar=False):
        self.copia_pendente = True
        self.copia_forçada = self.copia_forçada or forçar
        self.próxima_cópia = time.monotonic() + (0 if forçar or self.fechando else 1.5)

    def acompanhar_backup(self):
        try:
            local, extra, erro, falha_local = self.resultado_cópia.get_nowait()
        except Empty:
            pass
        else:
            self.copia_ativa = False
            self.falha_local = falha_local
            if falha_local:
                self.resumo_backup.set('Backup automático pendente')
            elif erro:
                self.resumo_backup.set('Backup local salvo · cópia extra pendente')
            else:
                self.resumo_backup.set('Backup automático atualizado')
            if local:
                try:
                    data = datetime.fromtimestamp(local.stat().st_mtime).strftime('%d/%m/%Y às %H:%M')
                except OSError:
                    data = 'hora indisponível'
                self.status_backup.set(f'Última cópia local: {data}.')
            if falha_local:
                self.status_backup.set('Backup automático pendente: não foi possível gravar a cópia local.')
            elif erro:
                self.status_backup.set(self.status_backup.get() + ' Pasta extra indisponível.')
            elif extra:
                self.status_backup.set(self.status_backup.get() + ' Cópia extra disponível.')
            self.detalhe_backup.set(erro)

        if self.fechando and not self.copia_ativa and not self.copia_pendente:
            if self.falha_local:
                messagebox.showwarning('Backup automático pendente',
                    'O histórico continua no computador. Não foi possível criar a cópia automática ao fechar.',
                    parent=self.raiz)
            self.raiz.destroy()
            return

        agora = time.monotonic()
        if not self.copia_ativa and agora >= self.próxima_cópia:
            self.copia_ativa = True
            self.copia_pendente = False
            forçar = self.copia_forçada
            self.copia_forçada = False
            self.próxima_cópia = agora + 45

            def copiar():
                try:
                    local, extra, erro = self.copias.executar(forçar)
                except (OSError, sqlite3.Error, ValueError) as erro:
                    self.resultado_cópia.put((None, None, str(erro), True))
                else:
                    self.resultado_cópia.put((local, extra, erro, False))

            Thread(target=copiar, daemon=True).start()

        self.raiz.after(250, self.acompanhar_backup)

    def fechar(self):
        if self.fechando:
            return
        if self.assistente is not None and self.assistente.janela.winfo_exists():
            if not self.assistente.guardar_e_fechar():
                return
        self.fechando = True
        self.aviso.configure(text='Fechando o aplicativo após conferir o backup local…')
        self.agendar_backup()

    def dados_e_backup(self):
        janela = self.janela('Dados e backup')
        área = ttk.Frame(janela, padding=21)
        área.pack(fill='both', expand=True)
        ttk.Label(área, text='Backup automático', font=('TkDefaultFont', 14, 'bold')).pack(anchor='w')
        ttk.Label(área, text='A cópia inclui os dados preenchidos, o histórico e os PDFs arquivados.',
                  wraplength=485).pack(anchor='w', pady=(7, 12))
        ttk.Label(área, text='Pasta local').pack(anchor='w')
        ttk.Label(área, text=str(self.copias.pasta), wraplength=485).pack(anchor='w', pady=(0, 9))
        caminho = tk.StringVar(janela)

        def atualizar_destino():
            try:
                destino = self.copias.destino()
            except OSError:
                destino = None
            caminho.set(str(destino) if destino else 'Pasta extra ainda não configurada.')

        def escolher_pasta():
            escolha = filedialog.askdirectory(parent=janela, title='Escolher pasta para a cópia extra')
            if escolha:
                if Path(escolha).resolve() == self.copias.pasta.resolve():
                    messagebox.showinfo('Pasta extra', 'Escolha uma pasta diferente da pasta do backup local.',
                                        parent=janela)
                    return
                try:
                    self.copias.configurar(Path(escolha))
                except OSError as erro:
                    messagebox.showerror('Não foi possível salvar o destino', str(erro), parent=janela)
                    return
                atualizar_destino()
                self.agendar_backup(forçar=True)

        atualizar_destino()
        def parar_cópia_extra():
            try:
                self.copias.configurar(None)
            except OSError as erro:
                messagebox.showerror('Não foi possível salvar o destino', str(erro), parent=janela)
                return
            atualizar_destino()
            self.agendar_backup()

        ttk.Label(área, text='Pasta extra (opcional)').pack(anchor='w')
        ttk.Label(área, textvariable=caminho, wraplength=485).pack(anchor='w')
        destinos = ttk.Frame(área)
        destinos.pack(fill='x', pady=(6, 10))
        ttk.Button(destinos, text='Escolher pasta extra', command=escolher_pasta).pack(side='left')
        ttk.Button(destinos, text='Usar apenas a pasta local', command=parar_cópia_extra).pack(side='left', padx=7)
        ttk.Label(área, textvariable=self.status_backup, wraplength=485).pack(anchor='w')
        ttk.Label(área, textvariable=self.detalhe_backup, wraplength=485).pack(anchor='w')
        ações = ttk.Frame(área)
        ações.pack(fill='x', pady=(12, 0))
        ttk.Button(ações, text='Atualizar backup agora',
                   command=lambda: self.agendar_backup(forçar=True), style='Primary.TButton').pack(side='left')
        ttk.Button(ações, text='Salvar cópia manual…',
                   command=lambda: self.backup(janela)).pack(side='left', padx=(8, 0))

    def backup(self, janela=None):
        janela = janela or self.raiz
        nome = f'repasses-backup-{datetime.now():%Y-%m-%d-%H%M%S}.sqlite3'
        destino = filedialog.asksaveasfilename(parent=janela, initialfile=nome,
                                                defaultextension='.sqlite3')
        if not destino:
            return
        try:
            self.repo.backup(destino)
            self.aviso.configure(text='Backup salvo. Guarde a cópia em local de acesso restrito.')
        except (OSError, sqlite3.Error) as erro:
            messagebox.showerror('Falha no backup', str(erro), parent=janela)

    @staticmethod
    def abrir_assinador():
        import webbrowser
        webbrowser.open(ASSINADOR)

    @staticmethod
    def abrir_serpro():
        import webbrowser
        webbrowser.open(SERPRO)

    @staticmethod
    def abrir_validador():
        import webbrowser
        webbrowser.open(VALIDAR)


class AssistenteRecibo:
    def __init__(self, app):
        self.app = app
        self.janela = app.janela('Novo recibo de repasse')
        self.janela.geometry('1050x730')
        self.janela.minsize(800, 620)
        self.janela.configure(background=PALETA['fundo'])
        self.janela.protocol('WM_DELETE_WINDOW', self.guardar_e_fechar)
        self.janela.bind('<Escape>', lambda _: self.guardar_e_fechar())
        self.etapa = 0
        self.origem = ''
        self.demonstrativo = None
        self.comprovante = None
        self.comprovante_bytes = None
        self.rascunho_timer = None
        self.anexos_alterados = False
        self.selo_rascunho = None
        self.conflito_rascunho = False
        self.indice = None
        self.opções = []
        self.resumos = 0
        self.arquivo = None
        self.escolha = None
        self.página = None
        self.ocupado = False
        self.manual = False
        anteriores = app.repo.listar()
        último = dict(anteriores[0]) if anteriores else {}
        self.entradas = {
            chave: tk.StringVar(self.janela, value=app.perfil.get(chave) or último.get(chave, '')
                                if chave in ('clinica', 'cnpj', 'cidade') else '')
            for chave, _ in DADOS_RECIBO
        }
        self.entradas.update(
            valor=tk.StringVar(self.janela),
            forma=tk.StringVar(self.janela),
            outra_forma=tk.StringVar(self.janela),
            data=tk.StringVar(self.janela),
            referencia_pix=tk.StringVar(self.janela),
        )
        self.recuperar_rascunho()

        cabeçalho = ttk.Frame(self.janela, style='Card.TFrame', padding=(23, 10))
        cabeçalho.pack(fill='x')
        if app.imagem_logo:
            tk.Label(cabeçalho, image=app.imagem_logo, background=PALETA['branco'],
                     borderwidth=0).pack(side='left', padx=(0, 10))
        ttk.Label(cabeçalho, text='Novo recibo de repasse', style='Brand.TLabel').pack(side='left')
        trabalho = ttk.Frame(self.janela, padding=(22, 13))
        trabalho.pack(fill='both', expand=True)
        trilha = ttk.Frame(trabalho)
        trilha.pack(fill='x', pady=(0, 11))
        self.passos = [ttk.Label(trilha, padding=(11, 7), style='StepText.TLabel') for _ in ETAPAS]
        for item in self.passos:
            item.pack(side='left', fill='x', expand=True)
        self.controles = {}
        self.campo_em_foco = None

        rodapé = ttk.Frame(trabalho)
        rodapé.pack(side='bottom', fill='x', pady=(12, 0))
        self.voltar = ttk.Button(rodapé, text='Voltar', command=self.retroceder)
        self.voltar.pack(side='left')
        ttk.Button(rodapé, text='Guardar e fechar', command=self.guardar_e_fechar).pack(side='left', padx=8)
        ttk.Button(rodapé, text='Descartar', command=self.cancelar).pack(side='left')
        self.avançar = ttk.Button(rodapé, text='Continuar', style='Primary.TButton', command=self.seguir)
        self.avançar.pack(side='right')
        corpo = ttk.Frame(trabalho)
        corpo.pack(fill='both', expand=True)
        self.contexto = ttk.Frame(corpo, padding=(14, 14), style='Card.TFrame', width=234)
        self.contexto.pack(side='right', fill='y', padx=(11, 0))
        self.contexto.pack_propagate(False)
        self.cartão = ttk.Frame(corpo, padding=(17, 13), style='Card.TFrame')
        self.cartão.pack(side='left', fill='both', expand=True)
        self.mostrar()
        for variável in self.entradas.values():
            variável.trace_add('write', self.entrada_alterada)

    def recuperar_rascunho(self):
        rascunho = self.app.repo.rascunho()
        if rascunho is None:
            return
        dados, self.demonstrativo, self.comprovante_bytes = rascunho
        self.selo_rascunho = dados['selo']
        self.manual = True
        self.arquivo = self.demonstrativo
        self.origem = dados['origem']
        self.página = Demonstrativo(*dados['página']) if dados['página'] else None
        self.comprovante = dados['comprovante']
        for chave, valor in dados['campos'].items():
            if chave in self.entradas:
                self.entradas[chave].set(valor)
        # Uma revisão restaurada volta ao pagamento para revalidar antes de emitir.
        self.etapa = max(1, min(dados['etapa'], 2))

    def agendar_rascunho(self):
        if self.demonstrativo is None:
            return
        if self.rascunho_timer:
            self.janela.after_cancel(self.rascunho_timer)
        self.rascunho_timer = self.janela.after(450, self.salvar_rascunho)

    def cancelar_timer(self):
        if self.rascunho_timer:
            self.janela.after_cancel(self.rascunho_timer)
            self.rascunho_timer = None

    def salvar_rascunho(self):
        self.cancelar_timer()
        if self.demonstrativo is None:
            return True
        dados = dict(etapa=self.etapa, origem=Path(self.origem).name, página=self.página,
                     comprovante=self.comprovante,
                     campos={chave: variável.get() for chave, variável in self.entradas.items()})
        anexos = (self.demonstrativo, self.comprovante_bytes) if self.anexos_alterados else None
        try:
            self.selo_rascunho = self.app.repo.salvar_rascunho(dados, anexos, esperado=self.selo_rascunho)
        except RascunhoAlterado as erro:
            self.conflito_rascunho = True
            self.erro.configure(text=str(erro))
            return False
        except (OSError, sqlite3.Error) as erro:
            self.erro.configure(text=f'Não foi possível guardar o rascunho: {erro}')
            return False
        self.anexos_alterados = False
        return True

    def guardar_e_fechar(self):
        salvo = self.salvar_rascunho()
        if not salvo and (not self.conflito_rascunho or not messagebox.askyesno(
                'Rascunho alterado', 'Fechar esta janela e manter a versão guardada pela outra janela?',
                parent=self.janela)):
            return False
        foi_guardado = salvo and self.demonstrativo is not None
        self.janela.destroy()
        self.app.atualizar_atalho_rascunho()
        if foi_guardado:
            self.app.aviso.configure(text='Rascunho guardado. Use Continuar rascunho para retomá-lo.')
        return True

    def cancelar(self):
        if not messagebox.askyesno('Descartar rascunho', 'Descartar os dados deste rascunho?',
                                   parent=self.janela):
            return
        self.cancelar_timer()
        try:
            self.app.repo.descartar_rascunho(self.selo_rascunho)
        except RascunhoAlterado:
            self.conflito_rascunho = True
            self.guardar_e_fechar()
            return
        except sqlite3.Error as erro:
            self.erro.configure(text=str(erro))
            return
        self.janela.destroy()
        self.app.atualizar_atalho_rascunho()

    def mostrar(self):
        self.controles.clear()
        for filho in self.cartão.winfo_children():
            filho.destroy()
        for índice, (nome, passo) in enumerate(zip(ETAPAS, self.passos)):
            passo.configure(text=f'{índice + 1}  {nome}',
                            style='StepFocus.TLabel' if índice == self.etapa else 'StepText.TLabel')
        self.voltar.configure(state='normal' if self.etapa > 0 else 'disabled')
        self.avançar.configure(state='normal', text=('Emitir recibo' if self.etapa == 3 else
                                                     'Revisar recibo' if self.etapa == 2 else 'Continuar'))
        títulos = ('Importe o demonstrativo', 'Confira os dados do recibo',
                   'Registre o pagamento', 'Revise antes de emitir')
        ttk.Label(self.cartão, text=títulos[self.etapa], style='Section.TLabel').pack(anchor='w')
        self.erro = ttk.Label(self.cartão, style='Error.TLabel', wraplength=480)
        self.erro.pack(side='bottom', fill='x', pady=(6, 0))
        (self.tela_relatorio, self.tela_dados, self.tela_pagamento, self.tela_revisao)[self.etapa]()
        self.atualizar_contexto()
        self.validar_etapa()

    def entrada_alterada(self, *_):
        self.agendar_rascunho()
        if self.etapa in (1, 2):
            self.validar_etapa()
            self.atualizar_contexto()

    def validar_etapa(self):
        if self.etapa not in (1, 2):
            return
        dados = {chave: variável.get() for chave, variável in self.entradas.items()}
        if self.etapa == 2 and 'outra_forma' in self.controles:
            campo, _ = self.controles['outra_forma']
            linha, título = self.campo_outra
            if dados['forma'] == 'Outra':
                campo.grid()
                título.grid()
            else:
                campo.grid_remove()
                título.grid_remove()
        for controle, estilo in self.controles.values():
            controle.configure(style=estilo)
        try:
            (validar_identidade if self.etapa == 1 else validar_pagamento)(dados)
        except CampoInvalido as erro:
            self.avançar.configure(state='disabled')
            self.erro.configure(text=str(erro))
            if erro.campo in self.controles:
                controle, estilo = self.controles[erro.campo]
                if self.campo_em_foco != erro.campo and self.entradas[erro.campo].get().strip():
                    controle.configure(style='Invalid.' + estilo)
        else:
            self.avançar.configure(state='normal')
            self.erro.configure(text='')

    def atualizar_contexto(self):
        for item in self.contexto.winfo_children():
            item.destroy()
        ttk.Label(self.contexto, text='Resumo do recibo', style='Section.TLabel').pack(anchor='w', pady=(0, 10))
        origem = self.página
        if self.etapa == 0:
            origem = self.opções[self.indice] if self.indice is not None else None
        entradas = self.entradas
        nome = origem.médico if self.etapa == 0 and origem else entradas['medico'].get()
        período = origem.período if self.etapa == 0 and origem else entradas['periodo'].get()
        linhas = [('Médico', nome), ('Período', período)]
        if origem:
            linhas.append(('Total do médico no relatório', 'R$ ' + origem.total_médico))
        if self.etapa >= 2 and entradas['valor'].get().strip():
            try:
                valor = brl(ler_valor(entradas['valor'].get().strip()))
                linhas.append(('Valor pago', valor))
            except ValueError:
                pass
        if not any(valor for _, valor in linhas):
            ttk.Label(self.contexto, text='Selecione um demonstrativo para ver os dados aqui.',
                      style='Quiet.TLabel', wraplength=190).pack(anchor='w')
        for título, valor in linhas:
            if valor:
                ttk.Label(self.contexto, text=título, style='Quiet.TLabel').pack(anchor='w', pady=(7, 1))
                ttk.Label(self.contexto, text=valor[:120], wraplength=194, style='Card.TLabel').pack(anchor='w')

    def dica(self, texto):
        ttk.Label(self.cartão, text=texto, style='Quiet.TLabel', wraplength=485).pack(
            anchor='w', pady=(4, 11))

    def tela_relatorio(self):
        self.dica('Importe o PDF do sistema e selecione o demonstrativo do médico.')
        trocar = ttk.Frame(self.cartão, style='Card.TFrame')
        trocar.pack(fill='x', pady=(0, 8))
        ttk.Button(trocar, text='Importar relatório PDF', style='Primary.TButton',
                   command=lambda: self.importar(False)).pack(side='left')
        ttk.Button(trocar, text='Usar PDF individual', command=lambda: self.importar(True)).pack(
            side='left', padx=7)
        if self.ocupado:
            for filho in trocar.winfo_children():
                filho.configure(state='disabled')
            self.dica('Lendo o relatório…')
        elif self.manual:
            self.dica(f'{Path(self.origem).name}\nOs dados serão preenchidos na próxima etapa.')
        elif self.opções:
            extras = f' · {self.resumos} página(s) de resumo fora do envio' if self.resumos else ''
            self.dica(f'{len(self.opções)} demonstrativo(s) reconhecido(s){extras}')
            área = ttk.Frame(self.cartão, style='Card.TFrame')
            área.pack(fill='both', expand=True)
            tabela = ttk.Treeview(área, columns=('nome', 'total', 'pagina'),
                                  show='headings', height=6, selectmode='browse')
            for chave, título, largura in (
                ('nome', 'Médico no relatório', 214), ('total', 'Total do médico', 121), ('pagina', 'Pág.', 45),
            ):
                tabela.heading(chave, text=título)
                tabela.column(chave, width=largura, minwidth=35)
            barra = ttk.Scrollbar(área, orient='vertical', command=tabela.yview)
            tabela.configure(yscrollcommand=barra.set)
            barra.pack(side='right', fill='y')
            tabela.pack(side='left', fill='both', expand=True)
            for índice, linha in enumerate(self.opções):
                tabela.insert('', 'end', iid=str(índice), values=(
                    linha.médico, linha.total_médico, linha.página))

            def seleção(_):
                selecionados = tabela.selection()
                self.indice = int(selecionados[0]) if selecionados else None
                self.avançar.configure(state='normal' if selecionados else 'disabled')
                self.atualizar_contexto()

            if self.indice is not None:
                tabela.selection_set(str(self.indice))
                tabela.see(str(self.indice))
            tabela.bind('<<TreeviewSelect>>', seleção)
        else:
            self.dica('O relatório pode conter vários médicos. A seleção define a única página que entra no envio.')
        self.avançar.configure(state='normal' if self.manual or self.indice is not None else 'disabled')

    def importar(self, manual):
        caminho = filedialog.askopenfilename(parent=self.janela, title='Escolher demonstrativo',
                                               filetypes=[('PDF', '*.pdf')])
        if not caminho:
            return
        if manual:
            try:
                conteúdo, _ = ler_documento(caminho)
            except (OSError, ValueError) as erro:
                self.erro.configure(text=str(erro))
                return
            if not messagebox.askyesno('Conferir demonstrativo',
                    'O PDF selecionado contém apenas o demonstrativo do médico deste recibo?',
                    parent=self.janela):
                return
            self.cancelar_timer()
            self.demonstrativo = None
            self.limpar_dados_individuais()
            self.manual, self.origem, self.arquivo = True, caminho, conteúdo
            self.indice = self.escolha = self.página = None
            self.opções = []
            self.mostrar()
            return
        fila = Queue()
        self.ocupado = True
        self.mostrar()
        self.avançar.configure(state='disabled')

        def ler():
            try:
                conteúdo, _ = ler_documento(caminho)
                try:
                    import pypdf
                except ModuleNotFoundError:
                    sys.path.append(str(instalar_leitor_pdf(PASTA_DADOS / 'componentes')))
                    import pypdf
                documento, páginas, resumos = ler_demonstrativo(conteúdo, pypdf)
                fila.put((pypdf, documento, páginas, resumos))
            except Exception as erro:
                fila.put(erro)

        def concluir():
            if not self.janela.winfo_exists():
                return
            try:
                resultado = fila.get_nowait()
            except Empty:
                self.janela.after(80, concluir)
                return
            self.ocupado = False
            if isinstance(resultado, Exception):
                self.mostrar()
                detalhe = str(resultado) if isinstance(resultado, (ValueError, OSError, BadZipFile)) else ''
                self.erro.configure(text=detalhe or 'Não foi possível ler o relatório. Use um PDF individual.')
                return
            self.leitor, self.arquivo, self.opções, self.resumos = resultado
            self.indice = 0 if len(self.opções) == 1 else None
            self.escolha = self.página = None
            self.cancelar_timer()
            self.demonstrativo = None
            self.manual, self.origem = False, caminho
            self.mostrar()

        Thread(target=ler, daemon=True).start()
        self.janela.after(80, concluir)

    def formulário(self, campos):
        grade = ttk.Frame(self.cartão, style='Card.TFrame')
        grade.pack(fill='x', pady=(4, 4))
        for coluna in range(2):
            grade.columnconfigure(coluna, weight=1, uniform='campo')
        primeiro = None
        for índice, (chave, legenda) in enumerate(campos):
            linha, coluna = divmod(índice, 2)
            rótulo = ttk.Label(grade, text=legenda, style='Card.TLabel')
            rótulo.grid(row=2*linha, column=coluna, sticky='w', padx=5)
            if chave == 'forma':
                controle = ttk.Combobox(grade, textvariable=self.entradas[chave], state='readonly',
                                        values=FORMAS, width=18)
            else:
                controle = ttk.Entry(grade, textvariable=self.entradas[chave], width=18)
            controle.grid(row=2*linha+1, column=coluna, sticky='ew', padx=5, pady=(4, 11))
            self.controles[chave] = controle, 'TCombobox' if chave == 'forma' else 'TEntry'
            controle.bind('<FocusIn>', lambda _, campo=chave: self.foco(campo))
            controle.bind('<FocusOut>', lambda _: self.foco(None))
            if chave == 'outra_forma':
                self.campo_outra = linha, rótulo
            if primeiro is None:
                primeiro = controle
        if primeiro:
            primeiro.focus_set()

    def foco(self, campo):
        self.campo_em_foco = campo
        self.validar_etapa()

    def tela_dados(self):
        if self.página:
            self.dica(f'Página {self.página.página}. Revise o nome e complete a identificação.')
        else:
            self.dica('Preencha os dados que devem constar no recibo.')
        self.formulário(DADOS_RECIBO)

    def tela_pagamento(self):
        self.dica('Confirme o valor efetivamente pago, a forma de pagamento e a data.')
        self.formulário((('valor', 'Valor pago (R$)'), ('forma', 'Forma de pagamento'),
                        ('data', 'Data (DD/MM/AAAA)'), ('referencia_pix', 'Referência (opcional)'),
                        ('outra_forma', 'Descreva a forma de pagamento')))
        anexo = ttk.Frame(self.cartão, style='Card.TFrame')
        anexo.pack(fill='x', pady=(8, 0))
        nome = ttk.Label(anexo, text=Path(self.comprovante).name if self.comprovante else
                         'Comprovante interno (opcional)', style='Quiet.TLabel')
        nome.pack(side='left')

        def anexar():
            caminho = filedialog.askopenfilename(parent=self.janela, title='Escolher comprovante',
                                        filetypes=[('Comprovantes', ('*.pdf', '*.jpg', '*.jpeg', '*.png'))])
            if caminho:
                try:
                    self.comprovante_bytes, _ = ler_documento(caminho, True)
                    self.comprovante = Path(caminho).name
                    nome.configure(text=self.comprovante)
                    self.erro.configure(text='')
                    self.anexos_alterados = True
                    self.salvar_rascunho()
                except (OSError, ValueError) as erro:
                    self.erro.configure(text=str(erro))

        ttk.Button(anexo, text='Escolher arquivo', command=anexar).pack(side='right')
        if self.comprovante:
            ttk.Button(anexo, text='Remover', command=self.remover_comprovante).pack(side='right', padx=5)

    def remover_comprovante(self):
        self.comprovante = None
        self.comprovante_bytes = None
        self.anexos_alterados = True
        self.mostrar()
        self.salvar_rascunho()

    def limpar_dados_individuais(self):
        for chave in ('medico', 'cpf', 'periodo', 'valor', 'referencia_pix', 'forma', 'data', 'outra_forma'):
            self.entradas[chave].set('')
        self.comprovante = None
        self.comprovante_bytes = None

    def tela_revisao(self):
        recibo = self.dados_validados
        self.dica('Confira as informações que irão no PDF para assinatura.')
        ttk.Label(self.cartão, text=brl(recibo['centavos']), style='Total.TLabel').pack(anchor='w')
        self.dica(f"{recibo['forma']} · {data_br(recibo['data'])}")
        ttk.Separator(self.cartão).pack(fill='x', pady=(0, 5))
        marco = ttk.Frame(self.cartão, style='Card.TFrame')
        marco.pack(fill='x')
        linhas = [('Médico', recibo['medico'] + '  ·  CPF ' + recibo['cpf']),
                  ('Clínica', recibo['clinica'] + '  ·  CNPJ ' + recibo['cnpj']),
                  ('Período', recibo['periodo']), ('Local', recibo['cidade'])]
        if recibo['referencia_pix']:
            linhas.append(('Referência', recibo['referencia_pix']))
        for linha, (rótulo, valor) in enumerate(linhas):
            ttk.Label(marco, text=rótulo, style='Quiet.TLabel').grid(row=linha, column=0, sticky='nw', pady=4)
            ttk.Label(marco, text=valor, style='Card.TLabel', wraplength=420).grid(
                row=linha, column=1, sticky='w', padx=14, pady=4)
        self.dica('Anexos para o médico: demonstrativo individual e recibo para assinar no Gov.br.')

    def retroceder(self):
        self.etapa -= 1
        self.mostrar()
        self.salvar_rascunho()

    def seguir(self):
        dados = {chave: variável.get() for chave, variável in self.entradas.items()}
        try:
            if self.etapa == 0:
                if self.manual:
                    if self.demonstrativo is None:
                        self.anexos_alterados = True
                    self.demonstrativo = self.arquivo
                elif self.indice is not None:
                    nova = self.opções[self.indice]
                    if self.indice != self.escolha:
                        try:
                            página = extrair_página(self.arquivo, nova.página, self.leitor)
                        except Exception as erro:
                            raise ValueError('Não foi possível separar esta página. Confira o PDF individual.') from erro
                        self.limpar_dados_individuais()
                        self.entradas['medico'].set(nova.médico)
                        self.entradas['periodo'].set(nova.período)
                        self.demonstrativo, self.página, self.escolha = página, nova, self.indice
                        self.anexos_alterados = True
                else:
                    return
            elif self.etapa == 1:
                validar_identidade(dados)
                if self.página and dados['medico'].strip() != self.página.médico and not messagebox.askyesno(
                        'Conferir destinatário', 'Confirma que a página selecionada pertence ao médico informado?',
                        parent=self.janela):
                    return
            elif self.etapa == 2:
                self.dados_validados = validar(dados)
            else:
                self.avançar.configure(state='disabled')
                if not self.salvar_rascunho():
                    self.avançar.configure(state='normal')
                    return
                codigo = self.app.repo.cadastrar(
                    dados, self.demonstrativo, self.comprovante_bytes, self.app.logo_recibo,
                    total_relatorio=self.página.saldo if self.página else '',
                    total_medico_relatorio=self.página.total_médico if self.página else '',
                    concluir_rascunho=True, selo_esperado=self.selo_rascunho)
                self.janela.destroy()
                self.app.atualizar_atalho_rascunho()
                self.app.busca.set('')
                self.app.filtro.set('Todas as situações')
                self.app.exibir_registro(codigo)
                self.app.aviso.configure(text='Recibo emitido. Prepare o envio ao médico no histórico.')
                return
        except (OSError, ValueError, sqlite3.Error) as erro:
            self.erro.configure(text=str(erro))
            if isinstance(erro, CampoInvalido):
                self.validar_etapa()
                if erro.campo in self.controles:
                    self.controles[erro.campo][0].focus_set()
            else:
                self.avançar.configure(state='normal')
            return
        self.etapa += 1
        self.mostrar()
        self.salvar_rascunho()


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
