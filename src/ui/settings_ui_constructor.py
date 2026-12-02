import json
import html
import typing
import gradio as gr
from typing import Any, Callable, TypeVar, NamedTuple, Dict, TypedDict, Optional
import src.utils as utils
from src import runtime_state

logger = utils.get_logger()

from src.llm.client_base import ClientBase
from src.config.types.config_value_path import ConfigValuePath
from src.config.types.config_value_bool import ConfigValueBool
from src.config.types.config_value_float import ConfigValueFloat
from src.config.types.config_value_selection import ConfigValueSelection
from src.config.types.config_value_multi_selection import ConfigValueMultiSelection
from src.config.types.config_value_string import ConfigValueString
from src.config.config_value_constraint import ConfigValueConstraintResult
from src.config.types.config_value import ConfigValue, ConfigValueTag
from src.config.types.config_value_group import ConfigValueGroup
from src.config.types.config_value_int import ConfigValueInt
from src.config.types.config_value_visitor import ConfigValueVisitor
from src.ui.profile_ui_handler import ProfileUIHandler
from src.ui.connection_tests import check_xtts_url

# Multi-selections that are shown as two lists side by side, with the titles of the list of items that are not chosen and of those that are
DUAL_LIST_SETTINGS: dict[str, tuple[str, str]] = {
    'disabled_actions': ('Allowed actions', 'Disabled actions'),
}

# Fills in and handles the lists made by SettingsUIConstructor.get_dual_list_html. Part of the page's script (see StartUI)
DUAL_LIST_JS = """
() => {
    const getBox = (root) => document.querySelector('#' + root.dataset.target + ' textarea, #' + root.dataset.target + ' input');
    const parse = (text) => (text || '').split(',').map((item) => item.trim()).filter((item) => item);
    const setValue = (root, chosen) => {
        const box = getBox(root);
        if (!box) return;
        const value = chosen.join(', ');
        const prototype = box.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(prototype, 'value').set.call(box, value);
        root.dataset.rendered = value;
        box.dispatchEvent(new Event('input', {bubbles: true}));
    };
    const render = (root, chosen) => {
        const options = JSON.parse(root.dataset.options);
        for (const list of root.querySelectorAll('.dual-list-items')) {
            const isChosenList = list.dataset.side === 'right';
            list.replaceChildren();
            for (const option of options) {
                if (chosen.includes(option) !== isChosenList) continue;
                const item = document.createElement('div');
                item.className = 'dual-list-item';
                item.textContent = option;
                item.dataset.value = option;
                item.draggable = true;
                item.setAttribute('role', 'option');
                list.appendChild(item);
            }
        }
    };
    const getChosen = (root) => Array.from(root.querySelectorAll('.dual-list-items[data-side="right"] .dual-list-item')).map((item) => item.dataset.value);
    const move = (root, values, toSide) => {
        if (!values.length) return;
        let chosen = getChosen(root);
        if (toSide === 'right') {
            chosen = chosen.concat(values.filter((value) => !chosen.includes(value)));
        } else {
            chosen = chosen.filter((value) => !values.includes(value));
        }
        const options = JSON.parse(root.dataset.options);
        chosen = options.filter((option) => chosen.includes(option)); // kept in the order of the options
        render(root, chosen);
        setValue(root, chosen);
    };
    const getSelected = (list) => Array.from(list.querySelectorAll('.dual-list-item.selected')).map((item) => item.dataset.value);
    const setUp = (root) => {
        root.dataset.ready = '1';
        for (const list of root.querySelectorAll('.dual-list-items')) {
            let lastClicked = null;
            list.addEventListener('click', (event) => {
                const item = event.target.closest('.dual-list-item');
                if (!item) return;
                const items = Array.from(list.querySelectorAll('.dual-list-item'));
                if (event.shiftKey && lastClicked && items.includes(lastClicked)) {
                    const from = items.indexOf(lastClicked), to = items.indexOf(item);
                    items.forEach((other, index) => other.classList.toggle('selected', index >= Math.min(from, to) && index <= Math.max(from, to)));
                } else if (event.ctrlKey || event.metaKey) {
                    item.classList.toggle('selected');
                    lastClicked = item;
                } else {
                    items.forEach((other) => other.classList.toggle('selected', other === item));
                    lastClicked = item;
                }
                // a selection is in one list at a time
                for (const otherList of root.querySelectorAll('.dual-list-items')) {
                    if (otherList !== list) otherList.querySelectorAll('.selected').forEach((other) => other.classList.remove('selected'));
                }
            });
            list.addEventListener('dblclick', (event) => {
                const item = event.target.closest('.dual-list-item');
                if (item) move(root, [item.dataset.value], list.dataset.side === 'left' ? 'right' : 'left');
            });
            list.addEventListener('dragstart', (event) => {
                const item = event.target.closest('.dual-list-item');
                if (!item) return;
                // dragging an item that is not selected moves only that one
                const values = item.classList.contains('selected') ? getSelected(list) : [item.dataset.value];
                event.dataTransfer.setData('text/plain', JSON.stringify({from: list.dataset.side, values: values}));
                event.dataTransfer.effectAllowed = 'move';
            });
            list.addEventListener('dragover', (event) => { event.preventDefault(); list.classList.add('drag-over'); });
            list.addEventListener('dragleave', () => list.classList.remove('drag-over'));
            list.addEventListener('drop', (event) => {
                event.preventDefault();
                list.classList.remove('drag-over');
                try {
                    const data = JSON.parse(event.dataTransfer.getData('text/plain'));
                    if (data.from !== list.dataset.side) move(root, data.values, list.dataset.side);
                } catch (error) { /* something else was dropped */ }
            });
        }
        for (const button of root.querySelectorAll('.dual-list-buttons button')) {
            button.addEventListener('click', () => {
                const from = root.querySelector('.dual-list-items[data-side="' + (button.dataset.move === 'right' ? 'left' : 'right') + '"]');
                move(root, getSelected(from), button.dataset.move);
            });
        }
    };
    // The page is built after this runs, and the value can be changed from outside the lists (eg by the Default button)
    setInterval(() => {
        for (const root of document.querySelectorAll('.dual-list')) {
            const box = getBox(root);
            if (!box) continue;
            if (!root.dataset.ready) setUp(root);
            if (root.dataset.rendered !== box.value) {
                root.dataset.rendered = box.value;
                render(root, parse(box.value));
            }
        }
    }, 300);
}
"""

# Settings that get a `Test` button next to them: identifier -> check of the value currently typed in, returning (success, message)
VALUE_TESTS: dict[str, Callable[[str], tuple[bool, str]]] = {
    'xtts_url': check_xtts_url,
}

class SettingUIComponents(NamedTuple):
    input_ui: Any
    error_message: gr.Markdown

class SettingConfig(NamedTuple):
    config_value: ConfigValue
    create_input: Callable[[ConfigValue], Any]
    update_on_change: bool
    update_on_submit: bool
    update_on_blur: bool
    additional_buttons: list[tuple[str, Callable[[], Any]]]

class ModelConfig(TypedDict):
    dependent_config: str  # The config value this model depends on (e.g., "llm_api")
    model_list_getter: Callable[[str], Any]  # Function to get model list based on service

class SettingsUIConstructor(ConfigValueVisitor):
    def __init__(self, on_setting_changed: Callable[[ConfigValue], None] | None = None,
                 group_extras: dict[str, Callable[[], None]] | None = None,
                 groups_with_reset_all: set[str] | None = None,
                 group_sub_tabs: dict[str, list[tuple[str, Callable[[ConfigValue], bool] | None]]] | None = None) -> None:
        """
        Args:
            on_setting_changed: Optional callback that is called with the config value whenever a setting is changed in the UI
            group_extras: Per identifier of a settings group (a tab), a function that adds further UI elements below the settings of that group
            groups_with_reset_all: Identifiers of the settings groups (tabs) that get a button to reset all of their settings to the defaults
            group_sub_tabs: Per identifier of a settings group, the tabs its settings are divided over: the name of each tab with a function that
                tells whether a setting belongs in it. A setting goes into the first tab that takes it. None instead of a function: all remaining settings
        """
        super().__init__()
        self.__group_extras: dict[str, Callable[[], None]] = group_extras or {}
        self.__groups_with_reset_all: set[str] = groups_with_reset_all or set()
        self.__group_sub_tabs: dict[str, list[tuple[str, Callable[[ConfigValue], bool] | None]]] = group_sub_tabs or {}
        self.__on_setting_changed: Callable[[ConfigValue], None] | None = on_setting_changed
        self.__identifier_to_container: dict[str, Any] = {}
        self.__identifier_to_config_value: dict[str, ConfigValue] = {}
        self.__config_value_to_ui_element: dict[ConfigValue, Any] = {}
        self.__pending_shared_setting: SettingConfig | None = None
        self.__profile_handler: ProfileUIHandler | None = None

    @property
    def config_value_to_ui_element(self) -> dict[ConfigValue, gr.Column]:
        return self.__config_value_to_ui_element

    def _get_profile_handler(self) -> ProfileUIHandler:
        if self.__profile_handler is None:
            self.__profile_handler = ProfileUIHandler(
                self.__identifier_to_config_value,
                self.__config_value_to_ui_element,
            )
        return self.__profile_handler

    def setup_conditional_visibility(self, controlling_identifier: str, dependent_identifiers: list[str], is_visible: Callable[[Any], bool]) -> None:
        """Shows the given settings only while the value of another setting meets a condition.
        Has to be called (inside the gr.Blocks context) once all settings involved have been created

        Args:
            controlling_identifier: The setting whose value decides the visibility
            dependent_identifiers: The settings to show / hide
            is_visible: Returns whether the dependent settings should be shown for a given value of the controlling setting
        """
        controlling_value = self.__identifier_to_config_value.get(controlling_identifier)
        controlling_input = self.__config_value_to_ui_element.get(controlling_value) if controlling_value else None
        containers = [self.__identifier_to_container[i] for i in dependent_identifiers if i in self.__identifier_to_container]
        if controlling_input is None or not containers or not hasattr(controlling_input, "_id"):
            return

        def get_visibility(value: Any):
            try:
                visible = bool(is_visible(value))
            except Exception:
                visible = True
            return [gr.update(visible=visible) for _ in containers]

        for container in containers:
            container.visible = get_visibility(controlling_value.value)[0]["visible"]
        controlling_input.change(get_visibility, controlling_input, containers)

    def __create_tooltip(self, config_value: ConfigValue, is_second_setting: bool = False) -> str:
        """Creates the tooltip HTML for a config value"""
        constraints_html = (f'<p class="constraints">' + 
                          '<br>'.join(c.description for c in config_value.constraints) + 
                          '</p>' if config_value.constraints else '')
        tooltip_content = 'tooltip-content-right' if is_second_setting else 'tooltip-content-left'
        description_html = (config_value.description or "").replace("\n", "<br>")
        
        return f"""
        <div class="tooltip-container" role="tooltip" aria-label="{config_value.name} help">
            <span class="tooltip-icon" tabindex="0">?</span>
            <div class={tooltip_content}>
                <p>{description_html}</p>
                {constraints_html}
            </div>
        </div>
        """

    def __create_buttons(self, config_value: ConfigValue, 
                        create_input_component: Callable[[ConfigValue], Any],
                        input_ui: Any,
                        error_message: gr.Markdown,
                        additional_buttons: list[tuple[str, Callable[[], Any]]]) -> None:
        """Creates the buttons for a setting"""
        with gr.Row(elem_classes="button-container"):
            for btn_label, btn_action in additional_buttons:
                gr.Button(btn_label, variant="primary", size='sm').click(btn_action, outputs=input_ui)
            value_test = VALUE_TESTS.get(config_value.identifier)
            if value_test:
                test_button = gr.Button("Test", variant="primary", size='sm')
                if hasattr(test_button, "_id"):
                    # The value in the text box is passed in, so that a URL can be tested before it is applied
                    test_button.click(lambda value: self.__on_test_click(value_test, value), inputs=input_ui, outputs=None)
            if not additional_buttons:
                reset_button = gr.Button("Default", size='sm')
                if hasattr(reset_button, "_id"):
                    reset_button.click(
                        lambda: self.__on_reset_click(config_value, create_input_component), 
                        outputs = [input_ui, error_message]
                    )

    @staticmethod
    def __on_test_click(value_test: Callable[[str], tuple[bool, str]], value: str) -> None:
        try:
            is_success, message = value_test(value)
        except Exception as e:
            is_success, message = False, f'The test failed: {e}'
        if is_success:
            logger.info(message)
            gr.Info(message)
        else:
            logger.warning(message)
            gr.Warning(message)

    def __on_reset_click(self, config_value: ConfigValue, create_input_component: Callable[[ConfigValue], Any]):
        error_message = self.__on_change(config_value, config_value.default_value)
        new_input = create_input_component(config_value)
        return [new_input, error_message]

    def __setup_event_handlers(self, config_value: ConfigValue, 
                             input_ui: Any,
                             error_message: gr.Markdown,
                             update_on_change: bool,
                             update_on_submit: bool,
                             update_on_blur: bool) -> None:
        """Sets up the event handlers for an input component"""
        if hasattr(input_ui, "_id"):
            if update_on_change:
                input_ui.change(lambda x: self.__on_change(config_value, x), input_ui, error_message)
            if update_on_submit:
                input_ui.submit(lambda x: self.__on_change(config_value, x), input_ui, error_message)
            if update_on_blur:
                input_ui.blur(lambda x: self.__on_change(config_value, x), input_ui, error_message)

    def __create_setting_components(self, setting: SettingConfig, is_second_setting: bool = False) -> SettingUIComponents:
        """Creates the UI components for a single setting"""
        if isinstance(setting.config_value, ConfigValueBool):
            # dynamically change width of bool title depending on whether the setting shares a row with another setting
            elem_class = "setting-bool-container-wide" if ConfigValueTag.share_row in setting.config_value.tags else "setting-bool-container-narrow"
            with gr.Row(elem_classes=elem_class):
                input_ui = setting.create_input(setting.config_value)
                gr.HTML(self.__create_tooltip(setting.config_value, is_second_setting))
        else:
            self.__construct_name_description_constraints(setting.config_value, is_second_setting)
            with gr.Row(equal_height=True, elem_classes="setting-controls"):
                input_ui = setting.create_input(setting.config_value)
                input_ui.scale = 999
                self.__create_buttons(setting.config_value, setting.create_input, 
                                    input_ui, gr.Markdown(None), setting.additional_buttons)
            if setting.config_value.identifier in DUAL_LIST_SETTINGS:
                gr.HTML(self.get_dual_list_html(typing.cast(ConfigValueMultiSelection, setting.config_value)))
                
        error_message = self.__construct_initial_error_message(setting.config_value)
        
        self.__setup_event_handlers(
            setting.config_value, input_ui, error_message,
            setting.update_on_change, setting.update_on_submit, setting.update_on_blur
        )
        
        return SettingUIComponents(input_ui, error_message)

    def __create_paired_settings(self, setting1: SettingConfig, setting2: SettingConfig):
        """Creates two settings side by side in the same row"""
        with gr.Row():
            is_second_setting = False
            for setting in [setting1, setting2]:
                with gr.Column(variant="panel", scale=1) as container:
                    components = self.__create_setting_components(setting, is_second_setting)
                    is_second_setting = True
                    self.__identifier_to_container[setting.config_value.identifier] = container
                    self.__identifier_to_config_value[setting.config_value.identifier] = setting.config_value
                    self.__config_value_to_ui_element[setting.config_value] = components.input_ui

    def __create_single_setting(self, setting: SettingConfig):
        """Creates a single setting taking up the full row"""
        with gr.Column(variant="panel", scale=1) as container:
            components = self.__create_setting_components(setting)
            self.__identifier_to_container[setting.config_value.identifier] = container
            self.__identifier_to_config_value[setting.config_value.identifier] = setting.config_value
            self.__config_value_to_ui_element[setting.config_value] = components.input_ui

    def __create_config_value_ui_element(self, config_value: ConfigValue, 
                                       create_input_component: Callable[[ConfigValue], Any],
                                       update_on_change: bool = True, 
                                       update_on_submit: bool = False,
                                       update_on_blur: bool = False,
                                       additional_buttons: list[tuple[str, Callable[[], Any]]] = []):
        current_setting = SettingConfig(
            config_value, create_input_component,
            update_on_change, update_on_submit, update_on_blur,
            additional_buttons
        )

        if ConfigValueTag.share_row in config_value.tags:
            if self.__pending_shared_setting is not None:
                self.__create_paired_settings(self.__pending_shared_setting, current_setting)
                self.__pending_shared_setting = None
            else:
                self.__pending_shared_setting = current_setting
            return

        if self.__pending_shared_setting is not None:
            self.__create_single_setting(self.__pending_shared_setting)
            self.__pending_shared_setting = None
            
        self.__create_single_setting(current_setting)

    T = TypeVar('T')
    def __on_change(self, config_value: ConfigValue[T], new_value: T) -> gr.Markdown:
        result: ConfigValueConstraintResult = config_value.does_value_cause_error(new_value)
        if result.is_success:
            if config_value.value != new_value:
                config_value.value = new_value
                logger.info(f'{config_value.name} set to {config_value.value}')
                if runtime_state.is_conversation_active():
                    gr.Info('A conversation is in progress. This change will take effect once the conversation has ended.')
                if self.__on_setting_changed:
                    try:
                        self.__on_setting_changed(config_value)
                    except Exception as e:
                        logger.warning(f'Could not apply the change to {config_value.name}: {e}')
            return self.__construct_error_message_panel('', is_visible=False)
        else:
            return self.__construct_error_message_panel(result.error_message, is_visible=True)
     
    def __construct_error_message_panel(self, message: str, is_visible: bool) -> gr.Markdown:
        markdown = gr.Markdown(value=message, visible=is_visible, elem_classes="constraint-violation")
        return markdown

    def _construct_badges(self, config_value: ConfigValue):
        if len(config_value.tags) > 0:
            with gr.Row():
                for tag in config_value.tags:
                    gr.HTML(f"<b>{str(tag).upper()}</b>", elem_classes=["badge",f"badge-{tag}"])
                gr.Column()

    def __construct_name_description_constraints(self, config_value: ConfigValue, is_second_setting: bool = False):
        with gr.Row():
            description_html = (config_value.description or "").replace("\n", "<br>")
            tooltip_content = 'tooltip-content-right' if is_second_setting else 'tooltip-content-left'
            tooltip_html = f"""
            <div style="display: flex; align-items: center;">
                <h3 style="margin: 0; font-size: 1.25em;">{config_value.name}</h3>
                <div class="tooltip-container" role="tooltip" aria-label="{config_value.name} help">
                    <span class="tooltip-icon">?</span>
                    <div class={tooltip_content}>
                        <p>{description_html}</p>
                        {'<p>' + '<br>'.join(c.description for c in config_value.constraints if c.description is not None) + '</p>' if config_value.constraints else ''}
                    </div>
                </div>
            </div>
            """
            gr.HTML(tooltip_html)
        
    def __construct_initial_error_message(self, config_value: ConfigValue) -> gr.Markdown:
        result: ConfigValueConstraintResult = config_value.does_value_cause_error(config_value.value)
        return self.__construct_error_message_panel(result.error_message, is_visible=not result.is_success)

    def visit_ConfigValueGroup(self, config_value: ConfigValueGroup):
        if not config_value.is_hidden:
            settings = [cf for cf in config_value.value if not cf.is_hidden]

            reset_all_button = None
            if config_value.identifier in self.__groups_with_reset_all:
                with gr.Row():
                    reset_all_button = gr.Button(f"Reset All {config_value.name} to Default", size='sm', scale=0, min_width=260)

            sub_tabs = self.__group_sub_tabs.get(config_value.identifier)
            if sub_tabs:
                remaining = list(settings)
                with gr.Tabs():
                    for tab_name, belongs_in_tab in sub_tabs:
                        tab_settings = [cf for cf in remaining if belongs_in_tab is None or belongs_in_tab(cf)]
                        remaining = [cf for cf in remaining if cf not in tab_settings]
                        if tab_settings:
                            with gr.Tab(tab_name):
                                self.__construct_settings(tab_settings)
                if remaining: # settings no tab asked for are not left out
                    self.__construct_settings(remaining)
            else:
                self.__construct_settings(settings, self.__group_extras.get(config_value.identifier))

            if sub_tabs and config_value.identifier in self.__group_extras:
                self.__group_extras[config_value.identifier]()

            if reset_all_button is not None:
                self.__setup_reset_all(reset_all_button, config_value.name, settings)

    def __construct_settings(self, settings: list[ConfigValue], add_extras: Callable[[], None] | None = None) -> None:
        """Creates the UI elements of the given settings: the regular ones first, the advanced ones in a section that is closed at first

        Args:
            settings: The settings to create
            add_extras: Optional function that adds further UI elements between the regular and the advanced settings
        """
        regular_settings = [cf for cf in settings if ConfigValueTag.advanced not in cf.tags]
        advanced_settings = [cf for cf in settings if ConfigValueTag.advanced in cf.tags]

        for cf in regular_settings:
            cf.accept_visitor(self)
        self.__construct_pending_shared_setting()

        if add_extras:
            add_extras()

        if advanced_settings:
            with gr.Accordion(label="Advanced", open=False):
                for cf in advanced_settings:
                    cf.accept_visitor(self)
                self.__construct_pending_shared_setting()

    def __construct_pending_shared_setting(self) -> None:
        """A setting that shares its row is only created together with the one after it. At the end of a section there is none,
        and without this it would end up in the next section (or not be created at all)"""
        if self.__pending_shared_setting is not None:
            self.__create_single_setting(self.__pending_shared_setting)
            self.__pending_shared_setting = None

    def __setup_reset_all(self, reset_all_button: gr.Button, group_name: str, settings: list[ConfigValue]) -> None:
        """Makes the button reset the given settings to their default values, after asking for confirmation"""
        settings = [cf for cf in settings if cf in self.__config_value_to_ui_element]
        inputs = [self.__config_value_to_ui_element[cf] for cf in settings]
        if not inputs or not hasattr(reset_all_button, "_id"):
            return

        def reset_all(is_confirmed: bool):
            if not is_confirmed:
                return [gr.update() for _ in settings]
            for cf in settings:
                self.__on_change(cf, cf.default_value)
            gr.Info(f'All {group_name} have been reset to their defaults.')
            return [gr.update(value=cf.value) for cf in settings]

        # The question is asked in the browser. Its answer replaces the value of the (hidden) input passed to reset_all
        is_confirmed = gr.Checkbox(value=False, visible=False)
        question = f"Reset all {group_name} to their defaults? Your own changes to them will be lost."
        reset_all_button.click(reset_all, inputs=is_confirmed, outputs=inputs, js=f"() => [confirm({question!r})]")

    def visit_ConfigValueInt(self, config_value: ConfigValueInt):
        def create_input_component(raw_config_value: ConfigValue) -> gr.Number:
            config_value = typing.cast(ConfigValueInt, raw_config_value)
            return gr.Number(value=config_value.value,
                        precision=0,
                        show_label=False, 
                        container=False)
        
        self.__create_config_value_ui_element(config_value, create_input_component)

    def visit_ConfigValueFloat(self, config_value: ConfigValueFloat):
        def create_input_component(raw_config_value: ConfigValue) -> gr.Number:
            config_value = typing.cast(ConfigValueFloat, raw_config_value)
            return gr.Number(value=config_value.value, 
                    precision=2,
                    show_label=False, 
                    container=False,
                    step=0.1)
        
        self.__create_config_value_ui_element(config_value, create_input_component)

    def visit_ConfigValueBool(self, config_value: ConfigValueBool):
        def create_input_component(raw_config_value: ConfigValue) -> gr.Checkbox:
            config_value = typing.cast(ConfigValueBool, raw_config_value)
            return gr.Checkbox(label = config_value.name,
                                    value=config_value.value,
                                    show_label=False, 
                                    container=False,elem_classes="checkboxelement")
        
        self.__create_config_value_ui_element(config_value, create_input_component)

    def visit_ConfigValueString(self, config_value: ConfigValueString):
        def create_input_component(raw_config_value: ConfigValue) -> gr.Text:
            config_value = typing.cast(ConfigValueString, raw_config_value)
            count_rows = max(self.__count_rows_in_text(config_value.value), self.__count_rows_in_text(config_value.default_value))
            if count_rows == 1:
                return gr.Text(value=config_value.value,
                        show_label=False, 
                        container=False,
                        max_lines=1)
            else:
                return gr.Text(value=config_value.value,
                        show_label=False, 
                        container=False,
                        lines= count_rows,
                        elem_classes="multiline-textbox")

        additional_buttons: list[tuple[str, Callable[[], Any]]] = []
        if config_value.identifier == ProfileUIHandler.PARAMS_ID:
            additional_buttons = self._get_profile_handler().get_additional_buttons()

        self.__create_config_value_ui_element(config_value, create_input_component, False, True, True, additional_buttons)

        # Wire auto-load: when the profile model dropdown changes, load existing profile params
        if config_value.identifier == ProfileUIHandler.PARAMS_ID:
            self._get_profile_handler().setup_auto_load(config_value)
    
    def __count_rows_in_text(self, text: str) -> int:
        count_CRLF = text.count("\r\n")
        count_newline = text.count("\n")
        return count_CRLF + (count_newline - count_CRLF) + 1

    def visit_ConfigValueSelection(self, config_value: ConfigValueSelection):
        # Define special handlers for different identifiers
        special_handlers: Dict[str, ModelConfig] = {
            "model": {
                "dependent_config": "llm_api",
                "default_model": 'google/gemma-4-26b-a4b-it:free',
                "model_list_getter": ClientBase.get_model_list,
            },
            "vision_model": {
                "dependent_config": "vision_llm_api",
                "default_model": 'google/gemma-3-27b-it:free',
                "model_list_getter": ClientBase.get_model_list,
            },
            "function_llm": {
                "dependent_config": "function_llm_api",
                "default_model": 'google/gemma-4-26b-a4b-it:free',
                "model_list_getter": ClientBase.get_model_list,
            },
            "summary_llm": {
                "dependent_config": "summary_llm_api",
                "default_model": 'google/gemma-4-26b-a4b-it:free',
                "model_list_getter": ClientBase.get_model_list,
            },
            "profile_selected_model": {
                "dependent_config": "profile_selected_service",
                "default_model": 'google/gemma-4-26b-a4b-it:free',
                "model_list_getter": ClientBase.get_model_list,
            }
        }

        def update_model_list() -> gr.Dropdown:
            current_config = self.__identifier_to_config_value[config_value.identifier]
            return create_input_component(current_config)

        def create_input_component(raw_config_value: ConfigValue) -> gr.Dropdown:
            config_value = typing.cast(ConfigValueSelection, raw_config_value)
            
            # Handle special cases
            handler = special_handlers.get(config_value.identifier)
            if handler:
                service: str = self.__identifier_to_config_value[handler["dependent_config"]].value
                default_model = handler.get("default_model", 'google/gemma-4-26b-a4b-it:free')
                is_vision = config_value.identifier == 'vision_model'
                is_tool_calling = config_value.identifier == 'function_llm'
                # Only show API key error for main model to reduce noise
                show_key_error = config_value.identifier == 'model'
                model_list = handler["model_list_getter"](service, default_model, is_vision, is_tool_calling, show_key_error)
                selected_model = config_value.value
                
                if not model_list.is_model_in_list(selected_model):
                    selected_model = model_list.default_model
                    
                return gr.Dropdown(
                    value=selected_model,                        
                    choices=model_list.available_models,
                    multiselect=False,
                    allow_custom_value=model_list.allows_manual_model_input,
                    show_label=False,
                    container=False
                )
            
            # Default handling for non-special cases
            return gr.Dropdown(
                value=config_value.value,                        
                choices=config_value.options,
                multiselect=False,
                allow_custom_value=config_value.allows_custom_value,
                show_label=False,
                container=False
            )

        # Add update button only for special cases
        additional_buttons: list[tuple[str, Callable[[], Any]]] = []
        if config_value.identifier in special_handlers:
            additional_buttons = [("Update", update_model_list)]

        self.__create_config_value_ui_element(
            config_value,
            create_input_component,
            additional_buttons=additional_buttons
        )

    @staticmethod
    def get_dual_list_value_id(identifier: str) -> str:
        return f'dual-list-value-{identifier}'

    @staticmethod
    def get_dual_list_html(config_value: ConfigValueMultiSelection) -> str:
        """Two lists side by side (not chosen / chosen) that items are moved between. The lists are filled in and kept up to date by
        DUAL_LIST_JS, from the (hidden) text box that holds the setting's value"""
        left_title, right_title = DUAL_LIST_SETTINGS[config_value.identifier]
        options = html.escape(json.dumps(config_value.options), quote=True)
        target = SettingsUIConstructor.get_dual_list_value_id(config_value.identifier)
        return f"""
            <div class="dual-list" data-target="{target}" data-options="{options}">
                <div class="dual-list-column">
                    <div class="dual-list-title">{html.escape(left_title)}</div>
                    <div class="dual-list-items" data-side="left" role="listbox" aria-multiselectable="true" aria-label="{html.escape(left_title)}"></div>
                </div>
                <div class="dual-list-buttons">
                    <button type="button" data-move="right" title="Move the selected items to the right">&rarr;</button>
                    <button type="button" data-move="left" title="Move the selected items to the left">&larr;</button>
                </div>
                <div class="dual-list-column">
                    <div class="dual-list-title">{html.escape(right_title)}</div>
                    <div class="dual-list-items" data-side="right" role="listbox" aria-multiselectable="true" aria-label="{html.escape(right_title)}"></div>
                </div>
            </div>
            <div class="dual-list-hint">Click to select, Ctrl or Shift + click to select several. Drag between the lists, double-click, or use the arrows to move.</div>
        """

    @staticmethod
    def parse_dual_list_value(value: str) -> list[str]:
        return [item.strip() for item in str(value or '').split(',') if item.strip()]

    def __visit_dual_list(self, config_value: ConfigValueMultiSelection):
        """A multi-selection shown as two lists side by side. The value lives in a text box that is hidden by CSS: the lists write
        the chosen items to it, and the `Default` button (or anything else changing it) is picked up by the lists"""
        def create_input_component(raw_config_value: ConfigValue) -> gr.Textbox:
            config_value = typing.cast(ConfigValueMultiSelection, raw_config_value)
            return gr.Textbox(value=', '.join(config_value.value), show_label=False, container=False,
                              elem_id=self.get_dual_list_value_id(config_value.identifier), elem_classes="dual-list-value")

        self.__create_config_value_ui_element(config_value, create_input_component, update_on_change=False)
        text_box = self.__config_value_to_ui_element[config_value]
        error_message = gr.Markdown(value='', visible=False, elem_classes="constraint-violation")
        if hasattr(text_box, "_id"):
            text_box.change(lambda value: self.__on_change(config_value, self.parse_dual_list_value(value)), text_box, error_message)

    def visit_ConfigValueMultiSelection(self, config_value: ConfigValueMultiSelection):
        if config_value.identifier in DUAL_LIST_SETTINGS:
            self.__visit_dual_list(config_value)
            return

        def create_input_component(raw_config_value: ConfigValue) -> gr.Dropdown:
            config_value = typing.cast(ConfigValueMultiSelection, raw_config_value)
            values: list[str | int | float] = []
            for s in config_value.value:
                values.append(s)
            return gr.Dropdown(value=values,                        
                choices=config_value.options, # type: ignore
                multiselect=True,
                allow_custom_value=False, 
                show_label=False,
                container=False)
            
        self.__create_config_value_ui_element(config_value, create_input_component)

    def visit_ConfigValuePath(self, config_value: ConfigValuePath):
        def on_pick_click() -> str | None:
            return config_value.show_file_or_path_picker_dialog()

        def create_input_component(raw_config_value: ConfigValue) -> gr.Text:
            config_value = typing.cast(ConfigValuePath, raw_config_value)
            return gr.Text(value=config_value.value, show_label=False, container=False, max_lines=1)
        
        self.__create_config_value_ui_element(config_value, create_input_component, True, True, True, [("Browse...", on_pick_click)])

