Repasses da clínica
Aplicativo local para Windows

Primeira abertura

1. Extraia o ZIP para uma pasta.
2. Se o computador ainda não tem Python 3.10 ou superior, instale uma versão
   atual pelo site oficial https://www.python.org/downloads/windows/. No
   instalador, mantenha o suporte a Tcl/Tk e habilite o acesso ao Python pelo PATH
   se a opção for apresentada.
3. Abra Abrir-Repasses.cmd. Os dois arquivos do aplicativo devem ficar na
   mesma pasta.

O aplicativo abre em uma janela própria e usa um banco de dados local.
Não exige servidor, conta no aplicativo ou pacote adicional do Python.

Fluxo de trabalho

1. Exporte o demonstrativo do período do sistema da clínica e confirme o Pix.
2. Clique em Novo repasse. Anexe o demonstrativo em PDF, informe o valor pago
   e preencha os dados do recibo. Você pode anexar o comprovante do Pix agora
   ou mais tarde. O aplicativo gera um recibo próprio para aquele repasse.
3. Selecione o repasse e clique em Preparar envio. Salve os arquivos em uma
   pasta e copie o assunto e a mensagem. No e-mail da clínica, anexe apenas
   demonstrativo.pdf e recibo-para-assinar.pdf. A mensagem já traz o link do
   Gov.br. Revise o destinatário e o conteúdo do demonstrativo antes de enviar.
4. Depois de enviar o e-mail, use Marcar como enviado.
5. O médico confere o demonstrativo e usa o Gov.br (conta prata ou ouro) para
   assinar apenas o recibo. Depois, responde ao e-mail com o PDF assinado.
6. Selecione o repasse e anexe a resposta em Recibo assinado. Compare os dados
   do PDF com o repasse e use Validar no ITI para verificar a assinatura.
   O status Recibo arquivado indica que um arquivo foi anexado.

Cada arquivo pode ter até 20 MB. O valor do repasse é digitado pela clínica
com base no demonstrativo. O Pix continua sendo feito no banco da clínica,
que pode cobrar tarifas conforme o plano. O e-mail é enviado pela clínica.

Dados e backup

O banco de dados fica em %LOCALAPPDATA%\RepassesClinica\repasses.sqlite3.
O histórico e os anexos pertencem ao perfil Windows que usa o aplicativo.
Use Fazer backup e guarde o arquivo em local de acesso restrito.

Para restaurar, feche o aplicativo, preserve uma cópia do banco atual e
copie o backup para a pasta acima com o nome repasses.sqlite3. Abra o
aplicativo novamente. O banco, o backup e os PDFs exportados contêm dados
pessoais. Mantenha-os em pastas restritas à equipe autorizada.

Atualizações

Abra sempre pelo Abrir-Repasses.cmd. Na abertura, o programa consulta as
versões estáveis de zwendelreis/repasses-clinica no GitHub. Se houver uma
versão mais nova, ele confere o SHA-256 informado pelo GitHub e instala
somente o arquivo do aplicativo em %LOCALAPPDATA%\RepassesClinica\versoes.
O banco e os PDFs ficam no mesmo lugar. Quando a consulta falha, a versão
já disponível abre normalmente. A consulta pode acrescentar até 5 segundos
à abertura. Se levar mais tempo, ela continua em segundo plano e a versão
baixada entra na próxima abertura.

A atualização depende de uma Release publicada com repasses-atualizacao.zip.
Para um repositório privado, configure uma credencial do GitHub com leitura
de Contents apenas para esse repositório, pela variável REPASSES_GITHUB_TOKEN
do usuário do Windows. Nunca inclua a credencial nos arquivos do projeto.

Para publicar uma versão, atualize VERSION no formato v1.2.3 e envie
a alteração à branch main. O workflow de Release cria a tag e publica o
ZIP de instalação e o pacote de atualização. Atualizações do inicializador
exigem substituir o pacote de instalação.
