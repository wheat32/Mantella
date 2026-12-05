from pathlib import Path

import src.utils as utils
from src.wine import to_host_path
from src.llm.client_base import ClientBase

logger = utils.get_logger()


class SecretKeyFile:
    """GPT_SECRET_KEY.txt, the file a user's API key is read from. Its first line is the key"""
    FILE_NAME: str = 'GPT_SECRET_KEY.txt'

    @staticmethod
    def get_folders() -> list[Path]:
        """The folders the file is looked for in, in the order they are searched: the mod folder, then the folder of Mantella itself"""
        return [Path(utils.resolve_path()).parent.parent.parent, Path('.')]

    @staticmethod
    def is_key_missing(service: str) -> bool:
        """Whether the service needs an API key and there is none for it. Services on this computer or network need none"""
        if not service or utils.is_local_url(utils.resolve_service_endpoint(service)):
            return False
        return not ClientBase._get_api_key(service, show_error=False)

    @staticmethod
    def get_path_to_write() -> Path:
        """The file a new key is written to: the one that is there already, or else a new one in the mod folder"""
        folders = SecretKeyFile.get_folders()
        for folder in folders:
            if (folder / SecretKeyFile.FILE_NAME).is_file():
                return folder / SecretKeyFile.FILE_NAME
        return folders[0] / SecretKeyFile.FILE_NAME

    @staticmethod
    def clean_key(key: str | None) -> str:
        """A key as it was typed or pasted, without the line breaks and spaces that come along when copying it"""
        return ''.join(str(key or '').split())

    @staticmethod
    def save(key: str | None) -> Path:
        """Writes the key to the file, replacing what was in it. The key itself is never logged

        Raises:
            ValueError: if there is no key to write
            OSError: if the file cannot be written
        """
        cleaned = SecretKeyFile.clean_key(key)
        if not cleaned:
            raise ValueError('No key was entered')
        path = SecretKeyFile.get_path_to_write()
        with open(path, 'w', encoding='utf-8') as f:
            f.write(cleaned + '\n')
        logger.log(23, f'API key saved to {to_host_path(str(path.resolve()))}')
        return path
