"""Aplicativo local para preparar e arquivar repasses de honorários."""
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
import os
import re
import sqlite3
from tempfile import TemporaryDirectory
import textwrap
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

ASSINADOR = 'https://assinador.iti.br/'
VALIDAR = 'https://validar.iti.gov.br/'
MAX_DOCUMENTO = 20 * 1024 * 1024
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


def gerar_recibo(dados, codigo):
    def hex_pdf(texto):
        try:
            return texto.encode('cp1252').hex()
        except UnicodeEncodeError as exc:
            raise ValueError('Há um caractere incompatível com o PDF. Confira os dados do recibo.') from exc

    parágrafos = [
        f'Repasse {codigo}',
        '',
        f"Valor recebido: {brl(dados['centavos'])}",
        f"Data do pagamento: {data_br(dados['data'])}",
        f"Período do repasse: {dados['periodo']}",
    ]
    if dados['referencia_pix']:
        parágrafos.append(f"Identificador do Pix: {dados['referencia_pix']}")
    parágrafos.extend([
        '',
        f"Eu, {dados['medico']}, CPF {dados['cpf']}, declaro que recebi de "
        f"{dados['clinica']}, CNPJ {dados['cnpj']}, o valor de {brl(dados['centavos'])}, "
        f"pago por Pix em {data_br(dados['data'])}, em {dados['cidade']}, referente ao repasse "
        f"de honorários do período de {dados['periodo']}. Dou quitação ao valor deste repasse.",
        '',
        'Assinatura eletrônica do recebedor',
    ])
    linhas = [linha for parágrafo in parágrafos for linha in textwrap.wrap(parágrafo, 72) or ['']]
    comandos = ['BT /H 20 Tf 1 0 0 1 50 780 Tm <' +
                hex_pdf('Recibo de quitação de repasse') + '> Tj ET', 'BT /M 11 Tf']
    for índice, linha in enumerate(linhas):
        comandos.append(f'1 0 0 1 50 {737 - índice * 16} Tm <{hex_pdf(linha)}> Tj')
    comandos.append('ET\n')
    fluxo = '\n'.join(comandos)
    objetos = [
        '<< /Type /Catalog /Pages 2 0 R >>',
        '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] '
        '/Resources << /Font << /H 4 0 R /M 5 0 R >> >> /Contents 6 0 R >>',
        '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>',
        '<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>',
        f'<< /Length {len(fluxo)} >>\nstream\n{fluxo}endstream',
    ]
    pdf = '%PDF-1.4\n'
    posições = []
    for número, objeto in enumerate(objetos, 1):
        posições.append(len(pdf))
        pdf += f'{número} 0 obj\n{objeto}\nendobj\n'
    início = len(pdf)
    pdf += 'xref\n0 7\n0000000000 65535 f \n'
    pdf += ''.join(f'{posição:010} 00000 n \n' for posição in posições)
    pdf += f'trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n{início}\n%%EOF\n'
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
            CREATE TABLE IF NOT EXISTS documento (
                repasse TEXT REFERENCES repasse(id), tipo TEXT NOT NULL,
                nome TEXT NOT NULL, conteudo BLOB NOT NULL,
                PRIMARY KEY (repasse, tipo)
            );
        ''')

    def cadastrar(self, dados, demonstrativo, comprovante):
        dados = validar(dados)
        codigo = uuid4().hex[:12].upper()
        demonstrativo, _ = ler_documento(demonstrativo)
        recibo = gerar_recibo(dados, codigo)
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
        raiz.geometry('1050x710')
        raiz.minsize(800, 620)
        raiz.option_add('*Font', 'TkDefaultFont')
        estilo = ttk.Style(raiz)
        if 'vista' in estilo.theme_names():
            estilo.theme_use('vista')
        estilo.configure('Treeview', rowheight=29)
        estilo.configure('Title.TLabel', font=('TkDefaultFont', 19, 'bold'))
        estilo.configure('Section.TLabel', font=('TkDefaultFont', 12, 'bold'))

        base = ttk.Frame(raiz, padding=20)
        base.pack(fill='both', expand=True)
        topo = ttk.Frame(base)
        topo.pack(fill='x', pady=(0, 16))
        ttk.Label(topo, text='Repasses da clínica', style='Title.TLabel').pack(side='left')
        ttk.Button(topo, text='Fazer backup', command=self.backup).pack(side='right')
        ttk.Button(topo, text='Novo repasse', command=self.novo).pack(side='right', padx=8)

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

    def novo(self):
        janela = self.janela('Novo repasse')
        quadro = ttk.Frame(janela, padding=20)
        quadro.pack(fill='both', expand=True)
        quadro.columnconfigure((0, 1), weight=1)
        anteriores = self.repo.listar()
        anterior = anteriores[0] if anteriores else {}
        entradas = {}
        for índice, (chave, título) in enumerate(CAMPOS):
            linha, coluna = divmod(índice, 2)
            ttk.Label(quadro, text=título).grid(row=2*linha, column=coluna, sticky='w', padx=5)
            inicial = anterior['clinica'] if anteriores and chave == 'clinica' else ''
            if anteriores and chave == 'cnpj':
                inicial = anterior['cnpj']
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

        anexos = {}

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
            ttk.Button(quadro, text='Escolher arquivo',
                       command=lambda chave=tipo, rótulo=descrição: escolher(chave, rótulo)).grid(
                row=linha, column=1, sticky='e', padx=5, pady=5)
        ttk.Label(quadro, text='Use o valor do demonstrativo e confirme que o Pix já foi feito.',
                  wraplength=500).grid(row=12, columnspan=2, sticky='w', padx=5, pady=(8, 0))

        def salvar():
            try:
                if 'demonstrativo' not in anexos:
                    raise ValueError('Escolha o PDF do demonstrativo exportado do sistema.')
                dados = {chave: variável.get() for chave, variável in entradas.items()}
                codigo = self.repo.cadastrar(dados, anexos['demonstrativo'], anexos.get('pix'))
            except (OSError, ValueError, sqlite3.Error) as erro:
                messagebox.showerror('Não foi possível registrar', str(erro), parent=janela)
                return
            janela.destroy()
            self.recarregar(codigo)
            self.aviso.configure(text='Repasse registrado. Prepare o envio dos dois PDFs.')

        ttk.Button(quadro, text='Registrar repasse', command=salvar).grid(
            row=13, column=1, sticky='e', padx=5, pady=(12, 0))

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
