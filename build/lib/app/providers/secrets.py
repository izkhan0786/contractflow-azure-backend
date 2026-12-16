from typing import Protocol

from azure.identity.aio import ManagedIdentityCredential
from azure.keyvault.secrets.aio import SecretClient
from pydantic import SecretStr

from app.core.config import Settings


class SecretProvider(Protocol):
    async def get(self, name: str) -> str: ...


class EnvironmentSecrets:
    def __init__(self, values: dict[str, SecretStr]) -> None:
        self.values = values

    async def get(self, name: str) -> str:
        return self.values[name].get_secret_value()


class KeyVaultSecrets:
    def __init__(self, vault_url: str, client_id: str) -> None:
        self.vault_url = vault_url
        self.client_id = client_id

    async def get(self, name: str) -> str:
        async with ManagedIdentityCredential(client_id=self.client_id) as credential:
            async with SecretClient(
                vault_url=self.vault_url, credential=credential
            ) as client:
                secret = await client.get_secret(name)
                if not secret.value:
                    raise RuntimeError("Required secret is empty")
                return secret.value


def secret_provider(settings: Settings) -> SecretProvider:
    if settings.mode == "local":
        assert settings.database_url is not None
        return EnvironmentSecrets(
            {settings.database_secret_name: settings.database_url}
        )
    return KeyVaultSecrets(settings.key_vault_url, settings.managed_identity_client_id)
