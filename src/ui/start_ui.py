import html
import os
from fastapi import FastAPI
from fastapi.responses import FileResponse
import webbrowser
import gradio as gr
from src.config.config_loader import ConfigLoader
from src.http.routes.routeable import routeable
from src.ui.settings_ui_constructor import SettingsUIConstructor, DUAL_LIST_JS
from src.ui.log_buffer import get_log_buffer, get_console_log_file
from src.ui.memory_editor import MemoryEditor
from src.ui import process_control
from src.update_check import get_update_check, NewRelease
from src.wine import to_host_path
from src.config.definitions.tts_definitions import TTSDefinitions
from src.setup import MantellaSetup
from src.secret_key_file import SecretKeyFile
from src.config.definitions.game_definitions import GameEnum
import src.utils as utils

logger = utils.get_logger()


class StartUI(routeable):
    BANNER = "docs/_static/img/mantella_banner.png"
    def __init__(self, config: ConfigLoader) -> None:
        super().__init__(config)
        if getattr(config, 'check_for_updates', True):
            get_update_check().start(utils.get_version())
        self.__constructor = SettingsUIConstructor(self.__on_setting_changed,
                                                   group_extras={"Other": self.__generate_saved_logs_controls},
                                                   groups_with_reset_all={"Prompts"},
                                                   group_sub_tabs={"Prompts": [
                                                       ("All Games", lambda setting: not setting.identifier.startswith(("skyrim_", "fallout4_"))),
                                                       ("Skyrim", lambda setting: setting.identifier.startswith("skyrim_")),
                                                       ("Fallout 4", lambda setting: setting.identifier.startswith("fallout4_")),
                                                   ]})

    def create_main_block(self) -> gr.Blocks:
        with gr.Blocks(title="Mantella", fill_height=True, analytics_enabled=False, theme= self.__get_theme(), css=self.__load_css(), js=self.get_page_js()) as main_block:
            prerelease_label = utils.get_prerelease_label()
            if prerelease_label:
                gr.HTML(self.get_prerelease_banner_html(utils.get_version(), prerelease_label))
            # filled in once GitHub has answered (see __show_update_notice), hidden if there is nothing newer
            update_notice = gr.HTML("", visible=False)
            self.__generate_secret_key_prompt(main_block)
            # with gr.Tab("Settings") as tabs:
            settings_page = self.__generate_settings_page()
            # Options that configure the XTTS server Mantella starts itself are meaningless if XTTS runs on another machine
            self.__constructor.setup_conditional_visibility(
                "xtts_url", ["xtts_server_folder", "xtts_device", "xtts_deepspeed", "xtts_lowvram"],
                lambda xtts_url: TTSDefinitions.is_xtts_url_local(xtts_url))
            with gr.Tab("NPC Memories"):
                self.__generate_memory_page()
            # with gr.Tab("Chat with NPCs", interactive=False):
            #     self.__generate_chat_page()
            # with gr.Tab("NPC editor", interactive=False):
            #     self.__generate_character_editor_page()

            self.__generate_console_section()

            with gr.Row(elem_classes="custom-footer"):
                gr.HTML(self.get_footer_html(utils.get_version()))
            main_block.load(self.__show_update_notice, None, update_notice)
        return main_block

    def __generate_secret_key_prompt(self, main_block: gr.Blocks) -> None:
        """A dialog over the page that asks for the API key when the selected LLM service needs one and none is saved.
        It is checked for each time the page is loaded"""
        with gr.Group(visible=False, elem_id="mantella-key-modal") as modal:
            with gr.Column(elem_classes="mantella-key-card"):
                message = gr.Markdown("")
                key_input = gr.Textbox(label="API key", type="password", placeholder="Paste or type your key", lines=1, max_lines=1, elem_id="mantella-key-input")
                with gr.Row():
                    save_button = gr.Button("Save key", variant="primary")
                    later_button = gr.Button("Not now")

        def show_if_key_is_missing():
            service = str(getattr(self._config, 'llm_api', '') or '')
            try:
                is_missing = SecretKeyFile.is_key_missing(service)
            except Exception as e:
                logger.debug(f'Could not check whether an API key is saved: {e}')
                is_missing = False
            return gr.update(visible=is_missing), self.get_secret_key_message(service)

        def save_key(key: str):
            try:
                SecretKeyFile.save(key)
            except ValueError:
                gr.Warning('Enter your API key first.')
                return gr.update(visible=True), key
            except OSError as e:
                gr.Warning(f'The key could not be saved: {e}')
                return gr.update(visible=True), key
            self._config.mark_as_changed() # the LLM services are set up again with the new key
            gr.Info('API key saved.')
            return gr.update(visible=False), ''

        main_block.load(show_if_key_is_missing, None, [modal, message])
        save_button.click(save_key, key_input, [modal, key_input])
        key_input.submit(save_key, key_input, [modal, key_input])
        later_button.click(lambda: gr.update(visible=False), None, modal)

    @staticmethod
    def get_secret_key_message(service: str) -> str:
        return (f"### An API key is needed\n"
                f"Mantella has no key for **{service}**, the service selected under `Large Language Model`. Without one, NPCs cannot respond.\n\n"
                f"Paste your key below. It is saved as `{SecretKeyFile.FILE_NAME}` in your Mantella mod folder and stays on this computer. "
                f"If you run a model on your own computer instead, choose `Not now` and select that service in the settings.")

    def __show_update_notice(self):
        if not getattr(self._config, 'check_for_updates', True):
            return gr.update(visible=False)
        # the page usually opens while Mantella is starting: give GitHub a moment to answer
        new_release = get_update_check().get_result(wait_seconds=6)
        if not new_release:
            return gr.update(visible=False)
        return gr.update(value=self.get_update_notice_html(utils.get_version(), new_release), visible=True)

    @staticmethod
    def get_update_notice_html(current_version: str, new_release: NewRelease) -> str:
        kind = 'pre-release' if new_release.is_prerelease else 'version'
        return f"""
            <div class="update-notice">
                <span class="badge badge-update"><b>UPDATE</b></span>
                <span>A new {kind} of Mantella is available: <b>{html.escape(new_release.version)}</b> (this is {html.escape(current_version)}).
                <a href="{html.escape(new_release.url, quote=True)}" target="_blank" rel="noopener">See what is new and download it</a></span>
            </div>
        """

    @staticmethod
    def get_prerelease_banner_html(version: str, prerelease_label: str) -> str:
        """The badge shown at the top of the page for a build that is not a normal release"""
        kind = html.escape(prerelease_label.split('.')[0].upper()) # ALPHA, BETA, ...
        return f"""
            <div class="prerelease-banner">
                <span class="badge badge-prerelease"><b>{kind}</b></span>
                <span>Pre-release {html.escape(version)}: a test build that may have bugs.</span>
            </div>
        """

    @staticmethod
    def get_footer_html(version: str) -> str:
        version_html = f'<span class="mantella-version">Mantella {html.escape(version)}</span>' if version else ''
        return f"""
            <div class="custom-footer">
                <a href="https://art-from-the-machine.github.io/Mantella/" target="_blank">Mantella Installation Guide</a>
                {version_html}
            </div>
        """

    def __on_setting_changed(self, config_value):
        """Applies settings that can take effect right away, without waiting for Mantella's services to be set up again"""
        if config_value.identifier in ("save_console_logs", "console_log_max_size", "console_log_max_files"):
            setattr(self._config, config_value.identifier, config_value.value)
            MantellaSetup.apply_console_log_setting(self._config)

    def __delete_saved_logs(self) -> str:
        """Deletes the console logs saved by the `Save Console Logs` setting (not the regular logging.log)"""
        deleted = get_console_log_file().delete_saved_logs(self._config.save_folder, logger)
        logs_folder = to_host_path(os.path.join(self._config.save_folder, 'logs'))
        return f"Deleted {deleted} saved console log file(s) from `{logs_folder}`." if deleted else f"There are no saved console logs in `{logs_folder}`."

    def __generate_saved_logs_controls(self):
        """The button for deleting saved console logs, shown below the console log settings of the `Other` tab"""
        with gr.Row():
            delete_logs_button = gr.Button("Delete Saved Logs", size='sm', scale=0, min_width=160)
            delete_logs_status = gr.Markdown("")
        delete_logs_button.click(self.__delete_saved_logs, None, delete_logs_status)

    def _get_memory_editor(self) -> MemoryEditor:
        game_folder = "Fallout4" if self._config.game.base_game == GameEnum.FALLOUT4 else "Skyrim"
        return MemoryEditor(os.path.join(self._config.save_folder, "data", game_folder, "conversations"))

    def __generate_memory_page(self):
        """A page to view, edit and delete what NPCs remember of past conversations"""
        def refresh_npcs():
            return gr.Dropdown(choices=self._get_memory_editor().list_npcs(), value=None), "", ""

        def load_memory(npc: str | None):
            editor = self._get_memory_editor()
            latest_file = editor.get_latest_summary_file(npc)
            return editor.read_memory(npc), (f"Editing `{to_host_path(latest_file)}`" if latest_file else "")

        def save_memory(npc: str | None, text: str):
            return self._get_memory_editor().save_memory(npc, text)

        def delete_memory(npc: str | None):
            editor = self._get_memory_editor()
            message = editor.delete_memory(npc)
            return gr.Dropdown(choices=editor.list_npcs(), value=None), "", message

        gr.Markdown("After each conversation, NPCs store a summary of it as a memory. Here you can correct or remove memories (eg of a conversation that went wrong). Each paragraph is one remembered conversation. Changes apply from the next conversation with the NPC.")
        with gr.Row():
            npc_dropdown = gr.Dropdown(choices=self._get_memory_editor().list_npcs(), value=None, label="NPC (player / NPC)", scale=4)
            refresh_button = gr.Button("Refresh list", size='sm', scale=1)
        memory_text = gr.Text(label="Memories", lines=14, max_lines=30, interactive=True)
        with gr.Row():
            save_button = gr.Button("Save changes", variant="primary", size='sm')
            delete_button = gr.Button("Delete all memories of this NPC", variant="stop", size='sm')
        status = gr.Markdown("")

        npc_dropdown.change(load_memory, npc_dropdown, [memory_text, status])
        refresh_button.click(refresh_npcs, None, [npc_dropdown, memory_text, status])
        save_button.click(save_memory, [npc_dropdown, memory_text], status)
        delete_button.click(delete_memory, npc_dropdown, [npc_dropdown, memory_text, status])

    def __generate_console_section(self):
        """Shows Mantella's console output below the settings, along with buttons to stop / restart Mantella.
        The console can be collapsed. It starts out open in pre-release builds, where its output is what testing is about"""
        with gr.Column(elem_classes="console-section"):
            with gr.Row(elem_classes="console-header"):
                control_status = gr.Markdown("")
                restart_button = gr.Button("Restart Mantella", size='sm', scale=0, min_width=160)
                stop_button = gr.Button("Stop Mantella", variant="stop", size='sm', scale=0, min_width=160)
            with gr.Accordion(label="Console", open=self.is_console_open_by_default(utils.get_prerelease_label())):
                gr.HTML('<div class="mantella-console-frame">'
                        '<div id="mantella-console" class="mantella-console" role="log" aria-label="Mantella console output"></div>'
                        '<button id="mantella-console-bottom" class="mantella-console-bottom" type="button" title="Scroll to the newest lines" hidden>&#8595; Newest</button>'
                        '</div>')
            # Mantella goes away while these are still being answered. Without the progress display hidden, Gradio draws
            # an "Error" marker over the status text when it loses the connection
            restart_button.click(process_control.restart_mantella, None, control_status, show_progress="hidden")
            stop_button.click(process_control.stop_mantella, None, control_status, show_progress="hidden")

    @staticmethod
    def is_console_open_by_default(prerelease_label: str) -> bool:
        return bool(prerelease_label)

    @staticmethod
    def get_page_js() -> str:
        """The script that runs when the page has loaded: the console panel and the side-by-side lists"""
        return f"() => {{ ({StartUI.CONSOLE_JS})(); ({DUAL_LIST_JS})(); }}"

    # Polls the server for new log messages and appends them to the console panel
    CONSOLE_JS = """
    () => {
        let lastId = 0;
        let wasOffline = false;
        const poll = async () => {
            const panel = document.getElementById('mantella-console');
            const bottomButton = document.getElementById('mantella-console-bottom');
            if (panel && bottomButton && !panel.dataset.hasBottomButton) {
                // The button to jump to the newest lines is only shown while the console is scrolled up
                panel.dataset.hasBottomButton = '1';
                const update = () => { bottomButton.hidden = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 40; };
                panel.addEventListener('scroll', update);
                bottomButton.addEventListener('click', () => { panel.scrollTop = panel.scrollHeight; update(); });
            }
            if (panel) {
                try {
                    const response = await fetch('/mantella/logs?after=' + lastId, {cache: 'no-store'});
                    const data = await response.json();
                    wasOffline = false;
                    if (panel.dataset.marker && data.restarted_marker !== panel.dataset.marker) {
                        // Mantella has been restarted, so its log has started over: fetch it from the beginning
                        panel.dataset.marker = data.restarted_marker;
                        lastId = 0;
                        data.entries = [];
                    }
                    panel.dataset.marker = data.restarted_marker;
                    const stickToBottom = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 40;
                    for (const entry of data.entries) {
                        const line = document.createElement('div');
                        line.className = 'console-line console-' + entry.level;
                        line.textContent = '[' + entry.time + '] ' + entry.label + ': ' + entry.message;
                        panel.appendChild(line);
                        lastId = Math.max(lastId, entry.id);
                    }
                    while (panel.childElementCount > 2000) { panel.removeChild(panel.firstChild); }
                    if (stickToBottom && data.entries.length) { panel.scrollTop = panel.scrollHeight; }
                    // While the console is collapsed it cannot be scrolled. When it is opened again, it shows the newest lines
                    const isVisible = panel.offsetParent !== null;
                    if (isVisible && panel.dataset.wasHidden === '1') { panel.scrollTop = panel.scrollHeight; }
                    panel.dataset.wasHidden = isVisible ? '0' : '1';
                    if (bottomButton) { bottomButton.hidden = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 40; }
                } catch (error) {
                    if (!wasOffline) {
                        wasOffline = true;
                        const line = document.createElement('div');
                        line.className = 'console-line console-warning';
                        line.textContent = 'Lost connection to Mantella. Waiting for it to come back...';
                        panel.appendChild(line);
                        panel.scrollTop = panel.scrollHeight;
                    }
                }
            }
            setTimeout(poll, 1500);
        };
        poll();
    }
    """

    def __generate_settings_page(self) -> gr.Column:
        # with gr.Column() as settings:
        for cf in self._config.definitions.base_groups:
            if not cf.is_hidden:
                with gr.Tab(cf.name):
                    cf.accept_visitor(self.__constructor)
        return None #settings
    
    def __generate_chat_page(self):
        return gr.Column()
    
    def __generate_character_editor_page(self):
        return gr.Column() 

    def __get_theme(self):
        return gr.themes.Soft(primary_hue="green",
                            secondary_hue="green",
                            neutral_hue="zinc",
                            font=['Montserrat', 'ui-sans-serif', 'system-ui', 'sans-serif'],
                            font_mono=['IBM Plex Mono', 'ui-monospace', 'Consolas', 'monospace']).set(
                                input_text_size='*text_md',
                                input_padding='*spacing_md',
                            )

    
    def add_route_to_server(self, app: FastAPI):
        @app.get("/favicon.ico")
        async def favicon():
            return FileResponse(os.path.join(utils.resolve_path(), "Mantella.ico"))

        @app.get("/mantella/logs")
        def logs(after: int = 0):
            # the marker changes when Mantella is restarted, telling the page that entry ids have started over
            return {"entries": get_log_buffer().get_entries(after), "restarted_marker": str(os.getpid())}

        gr.mount_gradio_app(app,
                            self.create_main_block(),
                            path="/ui")
        
        link = f'http://localhost:{str(self._config.port)}/ui?__theme=dark'
        logger.log(24, f'\nMantella settings can be changed via this link:')
        logger.log(25, link)
        if self._config.auto_launch_ui == True and not process_control.was_restarted_from_ui():
            if not webbrowser.open(link, new=2):
                logger.warning('\nFailed to open Mantella settings UI automatically. To edit settings, see here:')
                logger.log(25, link)
    
    def __load_css(self):
        with open(os.path.join(utils.resolve_path(), 'src', 'ui', 'style.css'), 'r', encoding='utf-8') as file:
            css_content = file.read()
        return css_content
    
    def _setup_route(self):
        pass

    