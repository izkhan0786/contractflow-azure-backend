import argparse
import asyncio
import getpass
from uuid import UUID, uuid4

from sqlalchemy import select

from app.core.config import get_settings
from app.core.container import build_container
from app.core.security import hash_password
from app.domain.enums import Role
from app.domain.models import Team, User
from app.providers.azure import AzureSearch
from app.repositories.repository import Repository


async def execute(args: argparse.Namespace) -> None:
    settings = get_settings()
    services = await build_container(settings)
    try:
        if args.command == "create-index":
            if not isinstance(services.search, AzureSearch):
                raise ValueError("Index creation requires Azure mode")
            await services.search.create_index()
            print("Search index ready")
            return
        async with services.db.transaction() as session:
            repo = Repository(session)
            if args.command == "create-team":
                name = args.name.strip()
                if not 1 <= len(name) <= 120:
                    raise ValueError("Team name must contain 1 to 120 characters")
                team = Team(id=uuid4(), name=name)
                session.add(team)
                repo.audit("team.created", team=team.id, resource=team.id)
                print(team.id)
            elif args.command == "create-user":
                email = args.email.strip().casefold()
                if (
                    len(email) > 320
                    or email.count("@") != 1
                    or any(c.isspace() for c in email)
                ):
                    raise ValueError("Invalid email")
                if settings.mode == "local":
                    if args.subject:
                        raise ValueError("Local subjects are generated automatically")
                    subject = str(uuid4())
                    password = getpass.getpass("Password: ")
                    if password != getpass.getpass("Confirm password: "):
                        raise ValueError("Passwords differ")
                    hashed = await hash_password(password)
                else:
                    if not args.subject:
                        raise ValueError("Entra user object ID is required")
                    subject = str(UUID(args.subject))
                    hashed = None
                user = User(
                    id=uuid4(),
                    subject=subject,
                    email=email,
                    password_hash=hashed,
                    active=True,
                )
                session.add(user)
                repo.audit("user.provisioned", resource=user.id)
                print(user.id)
            elif args.command == "grant":
                await repo.lock_team(args.team)
                user = await repo.active_user(args.user, lock=True)
                if user is None:
                    raise ValueError("Unknown active user")
                await repo.set_membership(args.team, user.id, Role(args.role))
                repo.audit(
                    "membership.provisioned",
                    team=args.team,
                    resource=user.id,
                    details={"role": args.role},
                )
                print("Membership granted")
            elif args.command == "disable-user":
                user = await session.scalar(select(User).where(User.id == args.user))
                if user is None:
                    raise ValueError("User not found")
                user.active = False
                repo.audit("user.disabled", resource=user.id)
                print("User disabled")
    finally:
        await services.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Privileged provisioning operations")
    commands = parser.add_subparsers(dest="command", required=True)
    team = commands.add_parser("create-team")
    team.add_argument("name")
    user = commands.add_parser("create-user")
    user.add_argument("email")
    user.add_argument("--subject")
    grant = commands.add_parser("grant")
    grant.add_argument("team", type=UUID)
    grant.add_argument("user", type=UUID)
    grant.add_argument("role", choices=[role.value for role in Role])
    disable = commands.add_parser("disable-user")
    disable.add_argument("user", type=UUID)
    commands.add_parser("create-index")
    asyncio.run(execute(parser.parse_args()))


if __name__ == "__main__":
    main()
