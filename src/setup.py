import configparser
import logging
import os
from typing import Hashable
import src.color_formatter as cf
import src.utils as utils
import pandas as pd
import sys
from src.config.config_loader import ConfigLoader
from src.telemetry.telemetry import get_telemetry_manager
from src.actions.function_manager import FunctionManager
from src.ui.log_buffer import get_log_buffer, get_console_log_file, ConsoleLogFile
from src.wine import to_host_path, is_running_under_wine, HostPathLogFilter
import src.system_info as system_info

class MantellaSetup:
    def __init__(self):
        self.save_folder = ""
        self.config = None
        self.language_info = {}

    def initialise(self, config_file, logging_file, language_file, mantella_version) -> tuple[ConfigLoader, dict[Hashable, str]]:
        '''Initialize Mantella with configuration, logging, and language settings'''
        self._set_cwd_to_exe_dir()
        self.save_folder = utils.get_my_games_directory(self._get_custom_user_folder())
        self.config = ConfigLoader(self.save_folder, config_file)    
        self._setup_logging(os.path.join(self.save_folder, logging_file), self.config.advanced_logs)
        
        logger = utils.get_logger()
        FunctionManager.load_all_actions(disabled_actions=self.config.disabled_actions)
        if self.config.advanced_actions == 'Automatic':
            reason = 'the LLM supports tool calling' if self.config.advanced_actions_enabled else 'the LLM is not known to support tool calling'
            logger.log(23, f"Advanced Actions: {'on' if self.config.advanced_actions_enabled else 'off'} (Automatic: {reason})")
        FunctionManager.log_actions_enabled(self.config.advanced_actions_enabled)
        self.config.actions = FunctionManager.get_legacy_actions()

        self.apply_console_log_setting(self.config)
        try:
            for line in system_info.format_system_info(system_info.get_system_info(mantella_version, self.config.game, getattr(self.config, 'game_path', None), self.config.is_run_integrated)):
                logger.log(23, line)
        except Exception as e:
            logger.debug(f'Could not collect system information: {e}')
        # to_host_path shows the paths as they are on the host system when running under Wine / Proton
        logger.log(23, f'''Mantella.exe running in:
    {to_host_path(os.getcwd())}
Conversation histories, config.ini, and logging.log available in:
    {to_host_path(self.save_folder)}''')
        logger.log(23, f'''Mantella currently running for {self.config.game.display_name}. Mantella mod files located in: 
    {to_host_path(self.config.mod_path_base)}''')
        if not self.config.have_all_config_values_loaded_correctly:
            logger.error("Cannot start Mantella. Not all settings that are required are set to correct values:")
            violations = self.config.get_constraint_failures()
            for key in violations.keys():
                for line in violations[key]:
                    logger.error(line)

        # clean up old instances of exe runtime files
        utils.cleanup_mei(self.config.remove_mei_folders)
        utils.cleanup_tmp(os.path.join(self.config.save_folder, "data", "tmp"))
        utils.cleanup_tmp(os.path.join(utils.get_tmp_dir(), "voicelines")) # cleanup temp voicelines
        self.__keep_font_cache(self.config.save_folder)

        self.language_info = self._get_language_info(language_file, self.config.language)
        self._setup_telemetry(self.config, mantella_version)

        return self.config, self.language_info

    @staticmethod
    def apply_console_log_setting(config: ConfigLoader):
        """Starts / stops saving the console output to a file according to the `Save Console Logs` setting"""
        logger = utils.get_logger()
        console_log_file = get_console_log_file()
        was_saving = console_log_file.file_path is not None
        file_path = console_log_file.apply_setting(
            getattr(config, 'save_console_logs', False) is True, config.save_folder, logger,
            getattr(config, 'console_log_max_size', ConsoleLogFile.DEFAULT_MAX_SIZE_MB), getattr(config, 'console_log_max_files', ConsoleLogFile.DEFAULT_MAX_FILES))
        if file_path and not was_saving:
            logger.log(23, f'Console logs of this run are saved to: {to_host_path(file_path)}')

    def _set_cwd_to_exe_dir(self):
        '''Set the current working directory to the executable's directory if running as exe'''
        if getattr(sys, 'frozen', False): # if exe and not Python script
            # change the current working directory to the executable's directory
            os.chdir(os.path.dirname(sys.executable))

    def _get_custom_user_folder(self) -> str:
        '''Find Mantella's saved data folder from configuration file if it exists'''
        file_name = "custom_user_folder.ini"
        if not os.path.exists(file_name):
            return ""

        user_folder_config = configparser.ConfigParser()
        try:
            user_folder_config.read(file_name, encoding='utf-8')
            
        except Exception as e:
            utils.play_error_sound()
            logging.error(repr(e))
            logging.error(f"Unable to read / open '{file_name}'. If you have recently edited this file, please try reverting to a previous version. This error is normally due to using special characters.")
            logging.log(logging.WARNING, "Using default user folder in '../Documents/My Games/Mantella/'.")
            return ""      
        
        try:
            return user_folder_config.get("UserFolder","custom_user_folder")
        except Exception as e:
            utils.play_error_sound()
            logging.error(f"Could not find option 'custom_user_folder' in section 'UserFolder' in '{file_name}'.")
            logging.log(logging.WARNING, "Using default user folder in '../Documents/My Games/Mantella/'.")
            return ""

    def _setup_logging(self, file_name, advanced_logs=False):
        '''Configure logging with custom levels and formatters'''
        logging_level = logging.DEBUG if advanced_logs else logging.INFO
        logger = utils.get_logger()
        logger.propagate = False
        if is_running_under_wine() and not any(isinstance(f, HostPathLogFilter) for f in logger.filters):
            # every path in the log, the console and the web UI is shown as a path of the host system ('/mnt/...' instead of 'Z:\\mnt\\...')
            logger.addFilter(HostPathLogFilter())
        # setLevel (rather than assigning the level directly) also resets the logger's cache of enabled levels.
        # Without this, levels used before logging was set up (eg 'Startup' messages while loading the config) would stay disabled
        logger.setLevel(logging_level)

        # create custom formatter
        formatter = cf.CustomFormatter()

        # add formatter to ch
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging_level)
        console_handler.setFormatter(formatter)

        # Create a formatter for file output
        file_formatter = logging.Formatter('%(asctime)s %(levelname)s: %(message)s')

        # Create a file handler and set the formatter
        file_handler = logging.FileHandler(file_name, encoding='utf-8')
        file_handler.setLevel(logging_level)
        file_handler.setFormatter(file_formatter)

        # Add the handlers to the logger
        logger.addHandler(console_handler)
        logger.addHandler(file_handler)

        # keep recent messages in memory to show them in the web UI
        log_buffer = get_log_buffer()
        log_buffer.setLevel(logging_level)
        logger.addHandler(log_buffer)

        # custom levels
        logging.addLevelName(21, "INFO")
        logging.addLevelName(22, "INFO")
        logging.addLevelName(23, "INFO")
        logging.addLevelName(24, "Startup")
        logging.addLevelName(25, "INFO")

        logging.addLevelName(27, "STT")
        logging.addLevelName(28, "LLM")
        logging.addLevelName(29, "TTS")

        logging.addLevelName(41, "HTTP-in")
        logging.addLevelName(42, "HTTP-out")
        logging.addLevelName(43, "Queue")

    @staticmethod
    def __keep_font_cache(save_folder: str) -> None:
        """Gives matplotlib (used by the web UI) a folder of its own for its list of the system's fonts.
        Without one it can end up in a temporary folder that is emptied on every start, so that the fonts
        (thousands of them under Wine, which also sees those of Linux) are searched again each time the web UI is first opened"""
        if os.environ.get('MPLCONFIGDIR'):
            return
        try:
            font_cache_folder = os.path.join(save_folder, 'data', 'cache', 'matplotlib')
            os.makedirs(font_cache_folder, exist_ok=True)
            os.environ['MPLCONFIGDIR'] = font_cache_folder
        except OSError as e:
            utils.get_logger().debug(f'Could not create a folder for the font cache: {e}')

    def _get_language_info(self, file_name, language) -> dict[Hashable, str]:
        language_df = pd.read_csv(file_name)
        try:
            language_info: dict[Hashable, str] = language_df.loc[language_df['alpha2']==language].to_dict('records')[0]
            return language_info
        except:
            logging.error(f"Could not load language '{language}'. Please set a valid language in config.ini\n")
            return {}

    def _setup_telemetry(self, config: ConfigLoader, version: str):
        telemetry_manager = get_telemetry_manager()
        enable_telemetry = getattr(config, 'enable_telemetry', False)
        telemetry_manager.initialize(
            config=config,
            version=version,
            enable_telemetry=enable_telemetry,
        )
