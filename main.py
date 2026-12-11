"""Safe CLI entry point: importing this file never performs desktop actions."""
from local_agent.cli import app

if __name__ == "__main__":
    app()
