Repasses da clínica
Aplicativo local para Windows

Instalação no Windows

1. Baixe Repasses-da-Clinica-Instalador.exe na versão mais recente do GitHub.
2. Abra o instalador e siga as etapas. Ele inclui o Python e o leitor de PDF,
   instala para o usuário atual e cria um atalho no menu Iniciar. O atalho na
   área de trabalho pode ser desmarcado.
3. Abra Repasses da Clínica pelo atalho. O aplicativo verifica atualizações
   ao iniciar. É possível abrir e importar PDFs mesmo sem internet.

O instalador atende Windows 10 ou 11 de 64 bits compatível com aplicativos x64.
A instalação usa a mesma pasta de dados das edições anteriores no mesmo
usuário do Windows. O banco, documentos e backups ficam fora da instalação e
são preservados ao desinstalar. O ZIP continua disponível para uso portátil
com Python 3.10 ou superior e suporte a Tcl/Tk instalados.

Identidade da clínica

O aplicativo já vem com a marca da Promed Especialidades Médicas, o CNPJ
04.790.927/0001-23 e Guanambi - BA. Esses dados entram nos novos recibos.
Use Identidade da clínica para conferir ou alterar o cadastro e a marca.
Dados personalizados do cadastro local continuam sendo usados.

Fluxo de trabalho

1. Exporte o demonstrativo do período do sistema da clínica.
2. Abra Novo recibo. Na etapa Relatório, importe o PDF e selecione o
   demonstrativo do médico. A importação lê nome, período, subtotal da coluna
   MÉDICO e saldo final como valores distintos. O resumo do lote fica fora do
   envio. Para outro formato, use PDF individual.
3. Em Dados do recibo, confira o nome, o período e os dados de identificação.
   Em Pagamento, informe o valor efetivamente pago, a forma e a data. O
   avanço depende dos campos obrigatórios completos. A referência e o
   comprovante interno são opcionais.
4. Em Revisão, confira os dados e clique em Emitir recibo. No histórico,
   selecione o recibo e clique em Preparar envio. Salve os arquivos e copie
   a mensagem. No e-mail da clínica, anexe o demonstrativo individual e
   o recibo para assinatura. Depois, use Marcar como enviado.
5. Em Preparar envio, escolha Gov.br ou Certificado ICP-Brasil.
   No celular, o médico pode abrir diretamente o app gov.br e escolher
   Assinar documentos digitalmente. Com certificado pessoal ICP-Brasil,
   ele pode usar a opção Assinar PDF no Assinador Serpro, no padrão PAdES.
   Ele assina apenas o recibo e responde ao e-mail com o PDF. Anexe a resposta
   ao registro. Use Validar assinatura para abrir o ITI.

Na revisão, o total do médico vem da coluna MÉDICO do demonstrativo.
O valor pago é o que constará no recibo. A linha Total do repasse,
que registra o saldo da clínica, continua disponível no PDF exportado.

Cada arquivo pode ter até 20 MB. O valor quitado é confirmado pela clínica
com base no Pix efetuado. O Pix continua sendo feito no banco da clínica,
que pode cobrar tarifas conforme o plano. O e-mail é enviado pela clínica.

Central de repasses

A tela principal abre no mês em andamento. As setas navegam pelos meses
anteriores e retornam até o mês atual. Use Datas específicas para consultar
um intervalo, inclusive de um único dia. A consulta considera a data do
pagamento e inclui o primeiro e o último dia selecionados. Os contadores
mostram a situação dos recibos com pagamento naquele período.

Selecione um recibo na lista para ver seus documentos no painel à direita.
Use Anexar PDF assinado para guardar o arquivo devolvido pelo médico.
O recibo passa para Arquivados. Use Validar assinatura no ITI para verificar
a assinatura do documento. Para ver um comprovante, use Salvar cópia.

Histórico e resumo mensal

O histórico exibe 100 recibos por página. A busca considera todos os recibos
do período e da situação selecionados, inclusive os de outras páginas.
Use Todo o histórico para buscar em todos os meses. Assinaturas pendentes
mostra os recibos marcados como enviados cujo PDF assinado ainda falta.

Em Resumo mensal, acompanhe o valor pago por mês nos últimos 12 meses,
o total por forma de pagamento e os repasses por médico. Os valores são
somados a partir dos recibos cadastrados, pela data de pagamento informada.

As pastas criadas por Salvar arquivos para envio incluem o nome do médico,
a data em que os arquivos foram gerados e o código do recibo. Exportar
novamente cria outra pasta e preserva a anterior.

Relatório de repasses

Use Relatório de repasses para consultar qualquer intervalo. Escolha as
datas pelo calendário, use Este mês ou Últimos 7 dias, ou digite oito
dígitos para o aplicativo acrescentar as barras. Combine os filtros de
médico, pagamento e assinatura. As datas são inclusivas e se referem ao
pagamento informado no recibo. Assinado indica que um PDF assinado foi
anexado. A tabela é paginada.

Escolha o gráfico de evolução, de pagamento ou de assinatura. Exportar
relatório PDF gera o resumo com o gráfico selecionado e todos os
lançamentos filtrados, inclusive os de outras páginas da tela.

Dados e backup

O banco de dados fica em %LOCALAPPDATA%\RepassesClinica\repasses.sqlite3.
O aplicativo cria uma cópia automática em %LOCALAPPDATA%\RepassesClinica\Backups
ao abrir e após salvar dados. Cada cópia contém o histórico, os dados
preenchidos, o demonstrativo, o recibo, o comprovante de pagamento e o PDF
assinado, quando anexados. Depois que um demonstrativo individual é
selecionado, o rascunho também é salvo e pode ser retomado em Continuar rascunho.
Use Guardar e fechar para sair sem emitir. Descartar apaga o rascunho ativo.

O programa conserva a primeira cópia e as duas mais recentes de cada dia.
Em Dados e backup, use Escolher pasta extra para copiar automaticamente a
versão mais recente para um segundo disco ou uma pasta da clínica. Se a pasta
extra estiver indisponível, o programa mantém a cópia local e tenta novamente
enquanto estiver aberto e na próxima abertura. Os backups permanecem em
arquivos SQLite. Salvar cópia manual gera uma cópia adicional na pasta escolhida.

A pasta local usa o mesmo disco dos dados do aplicativo. Para proteger as
cópias contra a perda do disco, selecione um destino extra em outro dispositivo.
O banco, os backups e os PDFs exportados contêm dados pessoais. Guarde-os
em local de acesso restrito. As cópias são mantidas no computador ou na
pasta que a clínica configurar, sem envio ao GitHub.

Se um recibo não aparecer no mês atual, use Todo o histórico. Em Dados e
backup você pode conferir o caminho do banco em uso e selecionar Recuperar
de um backup. A recuperação adiciona recibos que faltam e seus anexos,
preserva os registros existentes e recupera o rascunho se não houver um em
andamento. O programa prepara uma cópia local antes de reiniciar pelo botão
de atualização.

Sincronização entre dois computadores

1. Atualize os dois computadores. No de casa, use a versão instalada pelo
   instalador 1.6.0 ou posterior para ter o componente de servidor.
2. No computador de casa, abra Sincronização e selecione Ativar servidor
   neste computador. O aplicativo precisa permanecer aberto quando outras
   instalações precisarem sincronizar. O servidor escuta apenas no próprio
   computador, em 127.0.0.1:8765.
3. Configure um endereço HTTPS na rede privada da clínica que encaminhe para
   127.0.0.1:8765. Por exemplo, se já houver uma rede Tailscale autorizada,
   o Tailscale Serve pode fazer o encaminhamento interno. Não publique a
   porta do aplicativo na internet.
4. No computador da clínica, abra Sincronização, informe o endereço HTTPS
   privado e a chave gerada em casa, e clique em Conectar a um servidor.
   Use a área Sincronização para acompanhar o primeiro carregamento.

O computador salva os recibos, demonstrativos, comprovantes e documentos
assinados localmente. Se a ligação cair, as alterações continuam no disco
e são enviadas em segundo plano quando o servidor voltar. O rascunho é
local ao dispositivo até a emissão. As pastas de envio exportadas também
permanecem na pasta escolhida no próprio computador.

Se dois computadores alterarem o mesmo recibo antes de enviar, o histórico
mostra a versão que chegou primeiro ao servidor. A outra versão continua
disponível no computador que a criou, em Sincronização > Revisar versões em
conflito. Salve os documentos de lá e reanexe o arquivo correto se necessário.

Mantenha uma cópia independente dos dados do servidor. A sincronização
transporta as mudanças do dia a dia. Em uma recuperação do servidor, a
identidade e o histórico de sincronização devem ser preservados por meio
da base completa do computador de casa. Uma cópia mais antiga pode exigir
reconciliação antes de reconectar os computadores.

Atualizações

Ao abrir pelo atalho ou pelo Abrir-Repasses.cmd, o programa procura e baixa
atualizações em segundo plano. A barra lateral mostra a versão e
o resultado da consulta. Também é possível clicar em Verificar atualização.
Quando aparecer Reiniciar e atualizar, clique para aplicar a versão baixada.
Se você fechar o programa normalmente, a versão entra na próxima abertura.

O inicializador verifica o SHA-256 do pacote e guarda a atualização em
%LOCALAPPDATA%\RepassesClinica\versoes. Se o GitHub estiver indisponível,
a versão local continua funcionando. O banco e os PDFs ficam na pasta de dados.
Quem tem o inicializador anterior à 1.4.3 precisa usar o novo instalador uma
vez para ativar o aviso e a verificação pela tela.

A atualização depende de uma Release publicada com repasses-atualizacao.zip.
Para um repositório privado, configure uma credencial do GitHub com leitura
de Contents apenas para esse repositório, pela variável REPASSES_GITHUB_TOKEN
do usuário do Windows. Nunca inclua a credencial nos arquivos do projeto.

Para publicar uma versão, atualize VERSION no formato v1.2.3 e envie
a alteração à branch main. O workflow de Release cria a tag e publica o
instalador EXE, o ZIP portátil e o pacote de atualização. Atualizações do
inicializador são distribuídas pelo instalador EXE e pelo ZIP portátil.
