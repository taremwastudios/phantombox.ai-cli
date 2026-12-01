import typer
from rich import print
from rich.console import Console

from phantombox import env

app = typer.Typer(
    name="phantombox",
    help="Local-first offline AI runtime (phantombox.ai)",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
)

import sys

# Force UTF-8 encoding on standard I/O streams on Windows
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

console = Console(force_terminal=True, legacy_windows=False) if sys.platform == "win32" else Console()

# Commands that manage authentication themselves and must not trigger the
# automatic startup session restoration (avoids duplicate network checks).
_AUTH_MANAGED_COMMANDS = {"/user", "user", "/logout", "logout"}


@app.callback(invoke_without_command=True)
def _startup_session_restore(
    ctx: typer.Context,
    no_restore: bool = typer.Option(
        False, "--no-restore", help="Skip automatic session restoration on startup",
    ),
    api: str = typer.Option(None, "--api", help="Core API management (e.g. --api keys, --api keys create, --api keys delete <id>)"),
) -> None:
    """Restore a previously saved PhantomBox Identity session on startup.

    Reads the securely stored token and validates it via GET /v1/auth/session.
    A valid session restores the user's identity (no email/OTP prompt); an
    expired or revoked one is cleared locally with a re-login notice; a
    network failure keeps the saved token untouched.
    """
    if api:
        _execute_api_command(api)
        raise typer.Exit(code=0)

    if ctx.invoked_subcommand in _AUTH_MANAGED_COMMANDS or no_restore:
        return

    # Fast path: nothing stored means nothing to validate on the network.
    try:
        from phantombox.identity_store import IdentityCredentialStore
        if not IdentityCredentialStore.load_credential():
            return
    except Exception:
        return

    try:
        from phantombox.identity import restore_saved_session
        restore_saved_session(quiet=True)
    except Exception:
        # Restoration must never break other CLI functionality.
        pass


@app.command(name="/logout", help="Sign out: revoke the session server-side and clear stored credentials")
def logout_slash_command():
    """POST /v1/auth/logout, revoke the session and delete the stored token."""
    _execute_logout_command()


@app.command(name="logout", help="Sign out: revoke the session server-side and clear stored credentials")
def logout_plain_command():
    """POST /v1/auth/logout, revoke the session and delete the stored token."""
    _execute_logout_command()


def _execute_logout_command() -> None:
    from phantombox.identity import run_identity_signout
    success = run_identity_signout()
    if not success:
        raise typer.Exit(code=1)


def _execute_api_command(api: str) -> None:
    """Handle `phantombox --api keys ...` Core API key management."""
    from phantombox.api_keys import run_keys_create, run_keys_delete, run_keys_list

    parts = api.strip().split()
    if not parts or parts[0] != "keys":
        console.print("[bold red][ERROR][/bold red] Unknown --api target. Available: keys")
        raise typer.Exit(code=1)

    sub = parts[1] if len(parts) > 1 else ""
    if sub in ("--help", "-h", "help"):
        console.print(
            "\n[bold cyan]Core API Key Management Commands:[/bold cyan]\n"
            "  [dim]Note: You must be signed in with PhantomBox Identity to interact with these services.[/dim]\n"
            "  • [cyan]phantombox --api keys[/cyan]                List all API keys in a line-free table\n"
            "  • [cyan]phantombox --api keys create[/cyan]         Create a new API key (prompts for name & expiry)\n"
            "  • [cyan]phantombox --api keys delete <id>[/cyan]   Revoke an API key by ID\n"
            "  • [cyan]phantombox --api keys --help[/cyan]        Show this help message\n"
        )
        return

    if sub in ("", "list"):
        if not run_keys_list(feedback=console.print):
            raise typer.Exit(code=1)
        return

    if sub == "create":
        def _ask(prompt_text: str) -> str:
            return console.input(f"[bold cyan]{prompt_text}[/bold cyan] ")
        if not run_keys_create(ask_prompt=_ask, feedback=console.print):
            raise typer.Exit(code=1)
        return

    if sub == "delete":
        if len(parts) < 3:
            console.print("[bold red][ERROR][/bold red] Missing key ID. Usage: phantombox --api keys delete <id>")
            raise typer.Exit(code=1)
        if not run_keys_delete(parts[2], feedback=console.print):
            raise typer.Exit(code=1)
        return

    console.print(f"[bold red][ERROR][/bold red] Unknown keys command '{sub}'. Available: list, create, delete")
    raise typer.Exit(code=1)


@app.command()
def setup(
    force: bool = typer.Option(False, "--force", help="Force re-install even if llama is found"),
    build: bool = typer.Option(False, "--build", help="Try to build from source"),
):
    """
    Check the environment and install llama.cpp if needed.
    """
    console.print("\n[bold blue]phantombox setup[/bold blue]\n")

    status = env.print_environment_status()

    if not status["all_critical_ok"]:
        console.print("[bold red]Critical requirements missing.[/bold red]")
        console.print("Please install the missing tools and run `phantombox setup` again.\n")
        raise typer.Exit(code=1)

    console.print("[green]Environment looks good.[/green]\n")

    from phantombox.llama_cpp import get_llama_binary, install_official, install_from_source

    existing = get_llama_binary()
    if existing and not force and not build:
        console.print(f"[green]llama.cpp already available:[/green] {existing}")
        console.print("Use [bold]phantombox setup --force[/bold] to reinstall.\n")
        return

    if build:
        success = install_from_source()
    else:
        success = install_official()

    if success:
        binary = get_llama_binary()
        console.print(f"\n[bold green]Setup complete![/bold green] → {binary}")
        console.print("You can now run:")
        console.print("  [cyan]phantombox pull <model-url>[/cyan]")
        console.print("  [cyan]phantombox chat <model>[/cyan]\n")
    else:
        console.print("\n[bold red]Could not install llama.cpp automatically.[/bold red]")
        console.print("You can try:")
        console.print("  • [cyan]phantombox setup --force[/cyan]")
        console.print("  • Or install manually with: [cyan]winget install llama.cpp[/cyan]")
        console.print("  • Or build from source later.\n")
        raise typer.Exit(code=1)


@app.command()
def pull(
    name: str = typer.Argument(..., help="Model name (e.g. qwen2.5-0.5b)"),
):
    """
    Download a model by name.
    """
    from phantombox.models import download_model

    success = download_model(name)
    if not success:
        raise typer.Exit(code=1)


@app.command()
def chat(
    model: str = typer.Argument(None, help="Optional model name to connect or start"),
):
    """
    Open the phantombox chat interface.
    """
    from phantombox.chat import run_chat
    run_chat(model)


@app.command()
def models(
    family: str = typer.Argument(
        None,
        help="Optional provider family to list (e.g. qwen, llama, gemma, phi, mistral, deepseek, other)",
    ),
    list_downloaded: bool = typer.Option(
        False, "--list", "-l", help="Show models already downloaded on this machine"
    ),
):
    """
    Show available model families or one family's pullable models.
    """
    from phantombox import models as models_mod

    if list_downloaded:
        models_mod.print_downloaded_models()
        return

    if family:
        if not models_mod.print_family_models(family):
            raise typer.Exit(code=1)
    else:
        models_mod.print_providers_overview()    


@app.command()
def info():
    """Show current phantombox paths and environment info."""
    env.print_environment_status()

@app.command()
def start(
    model: str = typer.Argument(..., help="Model name to start"),
    port: int = typer.Option(8080, help="Port to run the server on"),
):
    """Start a model server in the background."""
    from phantombox.runtime import start_model
    success = start_model(model, port=port)
    if not success:
        raise typer.Exit(code=1)


@app.command()
def stop(
    model: str = typer.Argument(..., help="Model name to stop"),
):
    """Stop a running model server."""
    from phantombox.runtime import stop_model
    success = stop_model(model)
    if not success:
        raise typer.Exit(code=1)


server_app = typer.Typer(help="Manage PhantomBox LAN AI server, auth, and discovery")
app.add_typer(server_app, name="server")


@server_app.command("start")
def cli_server_start(
    port: int = typer.Option(8443, "--port", "-p", help="Port to run server on"),
    host: str = typer.Option("0.0.0.0", "--bind", "-b", help="Host interface to bind to"),
    daemon: bool = typer.Option(False, "--daemon", "-d", help="Run in background daemon mode instead of foreground"),
):
    """Start the PhantomBox LAN AI server."""
    import os
    import sys
    import subprocess
    import time
    from phantombox.server import (
        start_server,
        get_local_ip,
        is_server_running,
        stop_server,
        _is_port_listening,
        _read_server_state,
        _clear_server_state,
        _is_pid_alive,
    )

    # Check if already running
    if is_server_running():
        state = _read_server_state() or {}
        running_port = state.get("port", port)
        console.print(f"[bold yellow]![/bold yellow] Server is already running on http://{get_local_ip()}:{running_port}")
        return

    if daemon:
        # Spawn detached background process running python -m phantombox.server
        cmd = [sys.executable, "-m", "phantombox.server"]
        try:
            if os.name == "nt":
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
                )
            else:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )

            # Wait briefly for server to bind port and start discovery beacon
            for _ in range(20):
                time.sleep(0.1)
                if _is_port_listening(port):
                    break

            if _is_port_listening(port):
                console.print(f"[bold green]✓[/bold green] PhantomBox server started in background (pid {proc.pid}) on http://{get_local_ip()}:{port}")
                console.print("[dim]Use 'phantombox server close' or '/server close' to stop it.[/dim]")
            else:
                console.print(f"[bold green]✓[/bold green] PhantomBox server launched in background (pid {proc.pid}).")
        except Exception as e:
            console.print(f"[bold red]✗[/bold red] Failed to start background daemon: {e}")
            raise typer.Exit(code=1)
        return

    success, msg = start_server(port=port, host=host)
    if not success:
        console.print(f"[bold red]✗[/bold red] {msg}")
        raise typer.Exit(code=1)

    console.print(f"[bold green]✓[/bold green] {msg}")
    console.print("[dim]Server is running in foreground. Press Ctrl+C to stop.[/dim]")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopping server...[/yellow]")
        stop_server()
        console.print("[green]Server stopped cleanly.[/green]")


@server_app.command("logs")
def cli_server_logs(
    tail: int = typer.Option(50, "--tail", "-n", help="Number of trailing log lines to view"),
    follow: bool = typer.Option(False, "--follow", "-f", help="Continuously output new log entries"),
):
    """View PhantomBox server connection and error logs."""
    import time
    from pathlib import Path
    from phantombox.server import get_server_log_path

    log_file = Path(get_server_log_path())
    if not log_file.exists():
        console.print(f"[dim]No log file found at {log_file} yet.[/dim]")
        return

    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    display_lines = lines[-tail:] if len(lines) > tail else lines
    console.print(f"[bold cyan]PhantomBox Server Logs ({log_file}):[/bold cyan]\n")
    for line in display_lines:
        if "[ERROR]" in line:
            console.print(f"[red]{line}[/red]")
        elif "POST" in line or "GET" in line:
            console.print(f"[green]{line}[/green]")
        else:
            console.print(line)

    if follow:
        try:
            with open(log_file, "r", encoding="utf-8", errors="replace") as f:
                f.seek(0, 2)  # seek to end
                while True:
                    line = f.readline()
                    if line:
                        clean = line.strip()
                        if "[ERROR]" in clean:
                            console.print(f"[red]{clean}[/red]")
                        elif "POST" in clean or "GET" in clean:
                            console.print(f"[green]{clean}[/green]")
                        else:
                            console.print(clean)
                    else:
                        time.sleep(0.5)
        except KeyboardInterrupt:
            pass


@server_app.command("close")
def cli_server_close():
    """Close and stop the PhantomBox LAN server."""
    from phantombox.server import stop_server
    success, msg = stop_server()
    if success:
        console.print(f"[bold green]✓[/bold green] {msg}")
    else:
        console.print(f"[bold yellow]![/bold yellow] {msg}")


@server_app.command("user")
def cli_server_user(
    username: str = typer.Argument(..., help="Username"),
    password: str = typer.Argument(..., help="Password"),
    privilege: str = typer.Option("regular", "--privilege", "-r", help="Privilege level: all | regular | use-only"),
):
    """Create or update a server user with privilege."""
    from phantombox.server import set_user
    if privilege not in ("all", "regular", "use-only"):
        console.print(f"[bold red]Invalid privilege:[/bold red] {privilege}. Must be 'all', 'regular', or 'use-only'.")
        raise typer.Exit(code=1)
    set_user(username, password, privilege)
    console.print(f"[bold green]✓[/bold green] User '[bold]{username}[/bold]' configured with privilege '[bold cyan]{privilege}[/bold cyan]'.")


@server_app.command("users")
def cli_server_users():
    """List configured server users."""
    from phantombox.server import list_users
    users = list_users()
    console.print(f"\n[bold cyan]Configured PhantomBox Server Users ({len(users)}):[/bold cyan]")
    if not users:
        console.print("  [dim]No users configured. Use: phantombox server user <name> <password> --privilege all[/dim]\n")
        return
    for u, priv in users.items():
        color = "red" if priv == "all" else ("yellow" if priv == "regular" else "blue")
        console.print(f"  • [bold]{u}[/bold]: [{color}]{priv}[/{color}]")
    console.print()


@server_app.command("status")
def cli_server_status():
    """Check PhantomBox server status and IP."""
    from phantombox.server import is_server_running, get_server_config, get_local_ip, list_users
    running = is_server_running()
    cfg = get_server_config()
    ip = get_local_ip()
    port = cfg.get("port", 8443)
    disc = cfg.get("discoverable", True)
    console.print(f"\n[bold cyan]PhantomBox Server Status:[/bold cyan]")
    console.print(f"  • Status: {'[bold green]ONLINE[/bold green]' if running else '[bold yellow]OFFLINE[/bold yellow]'}")
    console.print(f"  • Local IP: [bold]{ip}[/bold] (Port: {port})")
    console.print(f"  • Discoverable: {'[green]YES[/green]' if disc else '[red]NO[/red]'}")
    console.print(f"  • Registered Users: {len(list_users())}\n")


def _execute_user_command(
    signin: bool,
    signout: bool,
    status: bool,
    name: str | None,
    color: str | None,
    global_flag: bool,
) -> None:
    """Shared execution logic for phantombox /user and phantombox user commands."""
    from phantombox.identity import (
        print_identity_status,
        run_terminal_signin,
        run_identity_signout,
    )

    if signin:
        success = run_terminal_signin()
        if not success:
            raise typer.Exit(code=1)
        return

    if signout:
        success = run_identity_signout()
        if not success:
            raise typer.Exit(code=1)
        return

    if status:
        print_identity_status()
        return

    from phantombox.config import get_config_val, set_config_val

    if color:
        set_config_val("user_color", color)
        console.print(f"[bold green]✓[/bold green] User display color set to: [bold {color}]{color}[/bold {color}].")
        return

    if name:
        if global_flag:
            set_config_val("user_name", name)
            console.print(f"[bold green]✓[/bold green] User name permanently saved globally: [bold]{name}[/bold].")
        else:
            set_config_val("user_name", name)
            console.print(f"[bold green]✓[/bold green] User name set to: [bold]{name}[/bold].")
        return

    # No arguments provided: print current user status and usage
    current_name = get_config_val("user_name", "User")
    current_color = get_config_val("user_color", "#58a6ff")
    console.print(f"\n[bold cyan]PhantomBox User Configuration:[/bold cyan]")
    console.print(f"  • Display Name: [bold {current_color}]{current_name}[/bold {current_color}]")
    console.print(f"  • Display Color: [bold {current_color}]{current_color}[/bold {current_color}]")
    print_identity_status()
    console.print("[dim]Usage:[/dim]")
    console.print("  [cyan]phantombox /user --signin[/cyan]   Authenticate via terminal with PhantomBox Identity")
    console.print("  [cyan]phantombox /user --signout[/cyan]  Revoke and clear identity credentials")
    console.print("  [cyan]phantombox /user --status[/cyan]   Check active identity sign-in status")
    console.print("  [cyan]phantombox /user <name>[/cyan]     Set local user display name\n")


@app.command(name="/user", help="User identity & terminal authentication (/user --signin)")
def user_slash_command(
    name: str = typer.Argument(None, help="Optional user display name to configure"),
    signin: bool = typer.Option(False, "--signin", help="Sign in with terminal-based PhantomBox Identity"),
    signout: bool = typer.Option(False, "--signout", help="Sign out and revoke identity session"),
    status: bool = typer.Option(False, "--status", help="Show current identity authentication status"),
    color: str = typer.Option(None, "--color", help="Set user display color (e.g. cyan, #00ffcc)"),
    global_flag: bool = typer.Option(False, "--global", "-g", help="Save user name globally"),
):
    """Initiate terminal-based sign-in or manage user identity."""
    _execute_user_command(signin, signout, status, name, color, global_flag)


@app.command(name="user", help="User identity & terminal authentication (user --signin)")
def user_plain_command(
    name: str = typer.Argument(None, help="Optional user display name to configure"),
    signin: bool = typer.Option(False, "--signin", help="Sign in with terminal-based PhantomBox Identity"),
    signout: bool = typer.Option(False, "--signout", help="Sign out and revoke identity session"),
    status: bool = typer.Option(False, "--status", help="Show current identity authentication status"),
    color: str = typer.Option(None, "--color", help="Set user display color (e.g. cyan, #00ffcc)"),
    global_flag: bool = typer.Option(False, "--global", "-g", help="Save user name globally"),
):
    """Initiate terminal-based sign-in or manage user identity."""
    _execute_user_command(signin, signout, status, name, color, global_flag)


if __name__ == "__main__":
    app()