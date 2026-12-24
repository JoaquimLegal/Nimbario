# Nimbário

Guarde projetos na nuvem, envie arquivos comuns e deixe a IA recuperar apenas o que ela precisa. O Nimbário conecta agentes pelo MCP e executa transferências em segundo plano, mesmo que o chat seja fechado.

## Instalar no Linux

Requer Python 3.11+, [uv](https://docs.astral.sh/uv/), [rclone](https://rclone.org/install/) e [restic](https://restic.net/).

```bash
uv tool install 'git+https://github.com/JoaquimLegal/Nimbario.git@v0.1.1'
nimbario doctor
```

Em uma cópia local, use `uv sync` e `uv run nimbario`, ou `uv tool install --editable .` para instalar o comando no seu PATH.

## Primeira conexão

Use sua conta do Google existente. Habilite a Drive API, crie um cliente OAuth do tipo **App para computador** no Google Cloud e baixe o JSON. Na primeira configuração, indique o arquivo e a pasta que a IA pode usar. O Nimbário abre a aba e também imprime o link de login. [Credenciais do Google Cloud](https://console.cloud.google.com/apis/credentials) · [Credencial própria no rclone](https://rclone.org/drive/#making-your-own-client-id)

```bash
nimbario drive-login --credentials ~/Downloads/cliente.json --root ~/Projetos --open
nimbario drive-login-status
```

- **Acesso à conta.** O escopo padrão `drive` permite listar e organizar todos os arquivos acessíveis à sua conta. Para limitar o acesso aos arquivos autorizados ao aplicativo, use `--scope drive.file` e mantenha o mesmo cliente OAuth em outras instalações. A conta gratuita compartilha até 15 GB entre Drive, Gmail e Fotos. [Escopos do Drive](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) · [Armazenamento Google](https://support.google.com/googleone/answer/9312312?hl=pt-BR)
- **Outros serviços.** Configure um remoto rclone para OneDrive, Dropbox, S3, WebDAV ou outro [provedor compatível](https://rclone.org/overview/), e informe `--remote nome:pasta`. Cada perfil usa uma raiz remota e um conjunto de raízes locais explícitas. Para conectar outro perfil, acrescente `--profile nome`.
- **Recuperação.** A primeira configuração cria um cofre restic em `.nimbario-vault`. Guarde em segurança a senha do perfil, em `~/.local/state/nimbario/default.password` por padrão. Para abrir o mesmo cofre em outro computador, use o mesmo cliente OAuth e acrescente `--password-file caminho-da-copia` ao comando de login. Os tokens OAuth ficam na configuração privada do rclone para o perfil. A busca de projetos é reconstruída a partir dos snapshots remotos.
- **Consentimento.** Abra o link no navegador do mesmo computador em que o Nimbário roda. O callback do rclone usa `127.0.0.1:53682` e o link expira em dez minutos. Se o cliente OAuth externo estiver em modo **Testing**, o token do Drive em geral expira em sete dias. Perfis criados pelo login guiado usam `rclone --config ~/.local/state/nimbario/drive-login-default/rclone.conf config reconnect drive:` para reconectar, ajustando o caminho para seu perfil. [Expiração de tokens Google](https://developers.google.com/identity/protocols/oauth2#expiration)

## Usar com um agente

Instale ou aponte o agente para o executável `nimbario`. O servidor MCP roda localmente via `stdio`. O agente usa `connection_status` no primeiro contato e chama `start_drive_login` para devolver o link quando a conta precisa ser autorizada. Com `open_browser=true`, ele abre a aba neste computador quando você pedir. Depois de entrar, peça ao agente para checar `drive_login_status`. Se a credencial OAuth ainda não tiver sido configurada, o agente recebe o link do Google Cloud e o comando de configuração. Digite senha e dê consentimento no navegador. Guarde o JSON e os tokens no computador.

**Codex CLI**

```bash
codex mcp add nimbario -- nimbario mcp
codex mcp get nimbario
```

**Claude Code**

```bash
claude mcp add --scope user --transport stdio nimbario -- nimbario mcp
claude mcp get nimbario
```

**OpenCode**

Acrescente a entrada `nimbario` em `mcp` no seu `opencode.json` ou `~/.config/opencode/opencode.json`.

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "nimbario": {
      "type": "local",
      "command": ["nimbario", "mcp"],
      "enabled": true
    }
  }
}
```

Para outro agente, configure um servidor MCP local com comando `nimbario` e argumento `mcp`. Use o caminho absoluto do executável se o cliente tiver um PATH diferente. A [skill opcional](skills/nimbario/SKILL.md) ensina ao agente como preparar o primeiro acesso, tratar tarefas longas e oferecer a liberação de espaço.

## Arquivos comuns e backups

| Operação | Exemplo |
|---|---|
| Ver armazenamento | `nimbario space` |
| Criar uma pasta no Drive | `nimbario mkdir projetos` |
| Listar uma pasta | `nimbario ls projetos` |
| Enviar um arquivo | `nimbario upload ~/Projetos/relatorio.pdf projetos/relatorio.pdf` |
| Mover um arquivo na conta | `nimbario move projetos/relatorio.pdf arquivo/relatorio.pdf` |
| Baixar para um caminho novo | `nimbario download arquivo/relatorio.pdf ~/Projetos/recuperado.pdf` |
| Guardar um projeto com versões | `nimbario backup ~/Projetos/MeuApp --project meu-app --description 'Protótipo final'` |
| Encontrar projetos | `nimbario search protótipo` |
| Ver arquivos de uma versão | `nimbario files meu-app --prefix src` |
| Ler um arquivo pequeno | `nimbario read meu-app README.md` |
| Restaurar apenas um caminho | `nimbario restore meu-app ~/Projetos/revisao --path src/main.py` |
| Restaurar uma versão inteira | `nimbario restore meu-app ~/Projetos/restaurado --version ID_DA_VERSAO` |

Arquivos comuns ficam visíveis no provedor. Os backups usam o formato criptografado do restic. Cada versão publicada guarda o mesmo projeto com deduplicação e compressão. A busca por nome e descrição retorna a versão e a data. A prévia lê texto UTF-8 até 64 KiB. O backup padrão exclui `.env`, `.env.*`, `*.pem`, `*.key`, `.venv`, `node_modules` e `__pycache__`. Use `--full` quando quiser incluir tudo. O cofre, o estado do aplicativo e as credenciais ficam fora do acesso de arquivos comuns.

## Tarefas, avisos e estimativas

Envio, download, backup e restauração retornam um `job_id`. O processo continua separado do agente, enquanto o computador estiver ligado. Em um terminal, use `nimbario status ID`, `nimbario wait ID`, `nimbario cancel ID` ou `nimbario retry ID`. O MCP expõe as mesmas operações e um histórico de conclusão. O cancelamento pode ser solicitado até a fase de publicação do destino.

- **Aviso na hora.** No desktop Linux com `notify-send` e sessão D-Bus, o processo envia uma notificação ao terminar. Defina `NIMBARIO_NOTIFICATIONS=0` para desligar os avisos de desktop.
- **Histórico durável.** `nimbario events` lista os eventos desde um cursor. `nimbario events --follow` mantém um stream JSONL local. Nenhuma dessas operações chama um modelo.
- **Retomar uma conversa por opção.** `nimbario events --follow --agent codex --session ID_DA_CONVERSA --cursor ~/.local/state/nimbario-codex.cursor` usa a CLI do agente para gerar um único aviso por evento recebido. Também aceita `--agent claude` e `--agent opencode`. Inicie o receptor no workspace da conversa. Use `--job ID` para receber somente o resultado de uma tarefa ou `--profile nome` para filtrar um perfil. Isso usa o modelo apenas quando a tarefa termina, e depende de uma sessão retomável e autenticada no cliente.
- **Aviso em qualquer outro cliente.** `nimbario events --follow --cursor ~/.local/state/nimbario-events.cursor --exec /caminho/receptor` entrega cada evento ao executável local por stdin. O cursor só avança depois que o receptor retorna sucesso. Se o receptor falhar, o mesmo evento pode ser entregue de novo. Use `event_id` para deduplicar. MCP via stdio funciona dentro da sessão do cliente. A retomada do chat é feita pelo receptor escolhido.
- **Estimativa.** `nimbario estimate 10000000000 --rate-mbps 100` estima 800 segundos para 10 GB a 100 Mb/s. Sem taxa informada, usa registros das transferências recentes da mesma direção e perfil. Antes de existir uma amostra, o valor fica indisponível. Arquivamento restic mostra progresso de processamento. Envio e download de arquivos comuns mostram métricas de transferência quando o rclone as reporta.
- **Cota.** `space` mostra o total, o uso e o espaço livre quando o provedor informa esses dados, o espaço ocupado pelo repositório e o horário da leitura. `space projetos` mede uma pasta comum. A resposta inclui bytes e GB decimais. A ocupação do cofre mede objetos armazenados, e o tamanho lógico de uma versão mede os arquivos recuperáveis daquela versão.

O worker mantém tarefas e eventos num SQLite local em `~/.local/state/nimbario` ou `NIMBARIO_HOME`. Os backups usam bloqueios do restic e as tarefas são serializadas por perfil na mesma instalação. Uma falha pode deixar um envio temporário no provedor, identificado no erro da tarefa. Após desligar ou perder conexão, consulte o estado e repita a operação se necessário. A retomada de cada byte depois de reiniciar depende do provedor e do transporte.

## Liberar espaço com verificação

Quando um backup completo termina, o agente já pode oferecer a liberação de espaço. Faça a liberação em um terminal interativo.

```bash
nimbario backup ~/Projetos/MeuApp --project meu-app --full
nimbario wait ID_DA_TAREFA
nimbario release-local meu-app ~/Projetos/MeuApp --version ID_DA_VERSAO
```

A versão é restaurada temporariamente e comparada com a pasta local. A operação exige espaço temporário suficiente para a verificação. Depois de conferir e confirmar, a cópia vai para a lixeira do sistema. O espaço volta quando os itens forem removidos da lixeira. Para recuperar o espaço imediatamente, feche o projeto e use `--permanent` com a confirmação explícita `APAGAR`. Se os arquivos tiverem mudado, a liberação é interrompida. O MCP oferece o comando para o usuário e preserva a confirmação no terminal.

## Verificar a instalação

```bash
uv run python -m unittest discover -s tests -v
uv build
```

O teste integra a CLI, um servidor MCP via stdio e rclone/restic apontados para WebDAV em loopback. Confere arquivos restaurados, versões anteriores, reconexão com cache novo, cancelamento, conclusão fora da sessão MCP e entrega ao receptor com cursor. A primeira sessão autorizada no Google Drive é validada na conta do usuário. Cota e velocidade variam com o provedor e a conexão.

[Configuração MCP do Codex](https://developers.openai.com/codex/mcp) · [Claude Code](https://code.claude.com/docs/en/mcp) · [OpenCode](https://opencode.ai/docs/mcp-servers/) · [restic com rclone](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html#other-services-via-rclone)
