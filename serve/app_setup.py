"""Build and run the signed local server as the current Mac user."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import app_assets
import app_build
import app_bundle
import app_lease
import app_plan
import app_trial
import app_worker
import asset_copy
import layout
import service

ROOT = service.ROOT
APP = "DeepMountain.app"


def selection(catalog, extras=(), all_models=False):
    default = catalog["app_default"]
    return app_assets.selected_ids(catalog, catalog["models"] if all_models else [default, *extras])


def signing_identity(requested):
    listing = app_bundle.tool("security", "find-identity", "-v", "-p", "codesigning").decode()
    found = set(re.findall(r'^\s*\d+\) ([A-F0-9]{40}) "Apple Development: ', listing, re.M))
    if requested:
        found.intersection_update([requested.upper()])
    if not found:
        raise ValueError("need a valid Apple Development signing identity in the login keychain")
    if len(found) != 1:
        raise ValueError("multiple Apple Development identities. Select one with --identity SHA1")
    identity, = found
    # The parenthesized suffix in a certificate's name need not be its Team ID.
    certs = app_bundle.tool("security", "find-certificate", "-a", "-p", "-c", "Apple Development")
    for pem in re.findall(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", certs, re.S):
        der = ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
        if hashlib.sha1(der).hexdigest().upper() == identity:
            result = subprocess.run(["/usr/bin/openssl", "x509", "-noout", "-subject", "-nameopt", "sep_multiline"],
                                    input=pem + b"\n", capture_output=True, check=True, timeout=10)
            teams = re.findall(rb"^\s*OU\s*=\s*([A-Z0-9]{10})\s*$", result.stdout, re.M)
            if len(teams) == 1:
                return identity, teams[0].decode("ascii")
    raise ValueError("cannot identify the signing certificate's team")


def private(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    if path.resolve(strict=True) != path:
        raise ValueError("expected a physical setup directory")
    asset_copy._check_mode(path, stat.S_IFDIR | 0o700)
    asset_copy._no_acl([path])
    return path


def check_inputs():
    subprocess.run([sys.executable, "-IB", ROOT / "scripts/check-controller.py", ROOT / "docs/controller.json"],
                   check=True)


def bindings(folder, models, *, create=False):
    """Bind the exact selected resources and app to the versioned source inputs."""
    flags = [arg for name in models for arg in ("--model", name)]
    for program, manifest, args, name in (
            ("check-app-candidate.py", "app-candidate.json",
             [folder / "build.json", folder / "receipt.json", *flags], "app.sha256"),
            ("check-controller.py", "controller.json", [folder / "app.sha256"], "controller.sha256")):
        data = subprocess.check_output([sys.executable, "-IB", ROOT / "scripts" / program, ROOT / "docs" / manifest,
                                        "--bind", *args])
        if not re.fullmatch(rb"[0-9a-f]{64}\n", data):
            raise ValueError("unexpected verification result")
        path = folder / name
        if create:
            with path.open("xb") as out:
                out.write(data)
        elif path.is_symlink() or path.read_bytes() != data:
            raise ValueError("app or source binding changed. Review the build before starting")
    return data.decode("ascii").strip()


def sign_build(build, output, home, assets, models, identity, team):
    sums = {name: asset_copy.digest(build, name) for name in layout.BUILD_FILES}
    app = output / APP
    app_bundle.prepare(build, sums, app, identity, team, assets=assets, home=home, models=models)
    receipt = app_plan.receipt(app, identity, team, assets, models, home=home)
    for name, data in (("build", sums), ("receipt", receipt), ("signer", [identity, team])):
        (output / (name + ".json")).write_text(json.dumps(data))
    return receipt


def assemble(root, models, identity, team, recipe, inkling):
    import prepare_models

    cache = private(root / "downloads", create=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp)
        home = private(work / "inputs", create=True)
        output = private(work / "app", create=True)
        build = work / "engine"
        print("Building the pinned engine…", flush=True)
        log = work / "engine.log"
        try:
            converter = app_build.build(app_build.candidate(recipe), build, log=log,
                                        converter=(work / "convert.py") if inkling else None)
        except subprocess.CalledProcessError:
            if log.exists() and log.stat().st_size:
                saved = root / f"build-{work.name}.log"
                asset_copy._publish(log, saved)
                print(f"Private compiler log saved at {saved}", file=sys.stderr)
            raise
        with app_trial.window() as owns:
            print("Preparing " + ", ".join(models) + "…", flush=True)
            downloaded = prepare_models.prepare(home, cache, models, converter=converter)
            assets = app_assets.pack_manifest(home, models)
            owns()
            print("Signing and verifying the app…", flush=True)
            receipt = sign_build(build, output, home, assets, models, identity, team)
            bindings(output, models, create=True)
            owns()
            asset_copy._publish(output, root / "current")
            for folder in downloaded:
                shutil.rmtree(folder)
            if not any(cache.iterdir()):
                cache.rmdir()
    return receipt["plan"]


def inspect_existing(folder, requested, identity):
    private(folder)
    signer, team = json.loads((folder / "signer.json").read_bytes())
    record = json.loads((folder / "receipt.json").read_bytes())
    models = list(record["plan"]["models"])
    if (requested and requested != models) or (identity and identity.upper() != signer):
        raise ValueError("selection differs from the built app. See serve/README.md to change it")
    checked = app_plan.inspect(folder / APP, signer, team, record["sha256"], record["links"], models)
    canonical = service.recipe_check().canonical
    if canonical(checked) != canonical(record):
        raise ValueError("app differs from its original inspection")
    return checked, [signer, team], bindings(folder, models)


def existing(folder, requested, identity):
    return inspect_existing(folder, requested, identity)[0]["plan"]


def signed_slot(root, config):
    slot = "current"
    if "previous" in config:
        if not re.fullmatch("[0-9a-f]{64}", config["prepared"]):
            raise ValueError("invalid prepared app reference")
        slot = "upgrade-" + config["prepared"]
    return private(root / slot) if os.path.lexists(root / slot) else None


def upgrade_assets(root, work, config):
    """Use the login's last signed packs, or the existing packs on a migrated installation."""
    record = config["receipt"]
    slot = signed_slot(root, config)
    if slot is None or not os.path.lexists(slot / APP):
        return Path.home(), app_assets.reuse_packs(Path.home(), record)
    source = app_plan.assets(slot / APP)
    files, links = record["sha256"], record["links"]
    app_assets._tree(source, files, links)
    # Reuse the ordinary recipe checks on physical files. No downloads or model conversion.
    dest = work / ".mlx-serve"
    for folder in asset_copy._layout(files, links):
        (dest / folder).mkdir(mode=0o700)
    for name in files:
        app_assets._clonefile(source / name, dest / name)
    for name, target in links.items():
        (dest / name).symlink_to(target)
    return work, app_assets.reuse_packs(work, record)


def prepare_upgrade(root, folder, config):
    models = list(config["receipt"]["plan"]["models"])
    identity, team = config["signer"]
    source = signed_slot(root, config)
    old = config["receipt"]
    inputs = {"recipe_engine": app_build.BASE_SHA256, "additional_patch": app_build.PATCH}
    # A controller-only upgrade can verify the same signed bytes without
    # unlocking the signing key. Leave the old source and its bindings intact.
    if (source and old["inputs"] == inputs and old["plan"] == app_plan.plan(models)
            and os.path.lexists(source / APP) and os.path.lexists(source / "build.json")):
        print("Verifying the existing signed app and preparing the new controller…", flush=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            output = private(Path(tmp) / "signed", create=True)
            private(source / APP)
            shutil.copytree(source / APP, output / APP, symlinks=True, copy_function=app_assets._clonefile)
            app_assets._clonefile(source / "build.json", output / "build.json")
            asset_copy._check_mode(output / "build.json", stat.S_IFREG | 0o600)
            checked = app_plan.inspect(output / APP, identity, team, old["sha256"], old["links"], models)
            if checked != old or list(checked["plan"]["models"]) != models:
                raise ValueError("signed app differs from the installed inspection")
            for name, data in (("receipt", checked), ("signer", config["signer"])):
                (output / (name + ".json")).write_text(json.dumps(data))
            binding = bindings(output, models, create=True)
            asset_copy._publish(output, folder)
            return checked, [identity, team], binding
    if signing_identity(identity) != (identity, team):
        raise ValueError("the installed signing identity is unavailable")
    default = models[0]
    recipe = json.loads(service.SERVE_JSON.read_bytes())["models"][default]["recipe"]
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp)
        home, assets = upgrade_assets(root, work, config)
        build = work / "engine"
        print("Building the pinned engine for the existing selection…", flush=True)
        app_build.build(app_build.candidate(ROOT / "recipes" / recipe), build)
        output = private(work / "signed", create=True)
        print("Verifying model files and signing the upgrade…", flush=True)
        receipt = sign_build(build, output, home, assets, models, identity, team)
        binding = bindings(output, models, create=True)
        asset_copy._publish(output, folder)
        return receipt, [identity, team], binding


def upgrade(root, action):
    import controller_install as install
    import controller_manage as manage
    import controller_upgrade as change

    app_worker.unprivileged()
    private(root)
    if sys.platform != "darwin" or os.path.lexists(root / "session.sock") or not manage.installed():
        raise ValueError("upgrade requires an enrolled Mac with no foreground session")
    if action == "rollback":
        return change.request_rollback()
    state = manage._state()
    if state.stage not in ("retired", "legacy failure", "failed") or manage.site.engines():
        raise ValueError("Check ./deep-mountain status and stop the server before upgrading.")
    config = state.config
    seal = change.installed_seal(config)
    models = list(config["receipt"]["plan"]["models"])
    plan = app_plan.plan(models)
    change.same_selection(config["receipt"], plan)
    prepared = install.upgrade_id(seal, (ROOT / "docs/controller.json").read_bytes())
    folder = root / ("upgrade-" + prepared)
    if action != "activate" and not os.path.lexists(folder):
        inspection = prepare_upgrade(root, folder, config)
    elif not os.path.lexists(folder):
        raise ValueError("prepare the upgrade first")
    else:
        inspection = inspect_existing(folder, models, config["signer"][0])
    data = install.package(folder, plan, None, previous=seal, inspection=inspection)
    if manage._state() != state or change.installed_seal(config) != seal or manage.site.engines():
        raise ValueError("the installed service changed during preparation")
    if action == "prepare":
        print("Signed upgrade prepared. The installed service is unchanged.")
        return
    install.authorize(data)
    manage.wait_ready(after=state.exchange)


def setup(root, catalog, requested, identity):
    app_worker.unprivileged()
    if sys.platform != "darwin" or platform.machine() != "arm64" or tuple(
            map(int, platform.mac_ver()[0].split(".")[:2])) < (26, 2):
        raise ValueError("run on Apple silicon with macOS 26.2 or later")
    app_trial.require_idle()
    private(root, create=True)
    folder = root / "current"
    if os.path.lexists(folder):
        print("Checking the existing signed app…", flush=True)
        return existing(folder, requested, identity)
    models = requested or selection(catalog)
    names = {catalog["models"][i]["recipe"] for i in models}
    registry = json.loads(service.REGISTRY.read_bytes())["recipes"]
    recipes = {name: ROOT / registry[name]["path"] for name in names}
    need = max(json.loads((r / "recipe.json").read_bytes())["machine"]["memory_gb"] for r in recipes.values())
    if service.ram_gb() + 0.5 < need:
        raise ValueError(f"the selected recipes require {need} GiB of memory")
    inkling = "inkling-2-mini" in recipes
    if inkling and not shutil.which("python3.12"):
        raise ValueError("Inkling conversion requires python3.12 on PATH")
    signer, team = signing_identity(identity)
    recipe = recipes[catalog["models"][models[0]]["recipe"]]
    return assemble(root, models, signer, team, recipe, inkling)


def serve(path, model, port, token, check):
    """Hand the session to local clients over a user-private socket. Never persist the token."""
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        opened = path.lstat()
        try:
            listener.listen()
            listener.settimeout(1)
            check()
            print(f"Ready on loopback port {port} with {model}. Press Ctrl-C to stop.", flush=True)
            while True:
                check()
                try:
                    channel, _ = listener.accept()
                except socket.timeout:
                    continue
                with channel:
                    check()
                    channel.settimeout(1)
                    try:
                        channel.sendall(json.dumps([port, token, model]).encode())
                    except (ConnectionError, socket.timeout):
                        pass
        except KeyboardInterrupt:
            print("Stopping the worker…", flush=True)
        finally:
            if os.path.samestat(opened, path.lstat()):
                path.unlink()


def foreground_session(path):
    private(path.parent)
    info = path.lstat()

    def live():
        if (info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode)
                or not os.path.samestat(info, path.lstat())):
            raise ValueError("server session changed")

    live()
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(5)
        channel.connect(str(path))
        with channel.makefile("rb") as stream:
            port, token, model = json.loads(stream.read(512))
    if (type(port) is not int or not 1024 < port <= 65535 or port == service.PORT or
            not re.fullmatch("[a-f0-9]{64}", token) or not service.ID.fullmatch(model)):
        raise ValueError("invalid server session")
    return port, token, model, live


def client(path, args):
    if os.path.lexists(path):
        port, token, model, live = foreground_session(path)
    else:
        import controller_manage
        port, token, model, live = controller_manage.session()
    if args.action == "ask":
        body = {"model": args.model or model, "messages": [{"role": "user", "content": args.prompt}],
                "reasoning_effort": "none"}
        reply = app_trial.request(port, live, "/v1/chat/completions", 200, token, body)
        print(reply["choices"][0]["message"]["content"])
    else:
        live()
        env = dict(os.environ, OPENAI_API_KEY=token, OPENAI_MODEL=model,
                   OPENAI_BASE_URL=f"http://{service.HOST}:{port}/v1")
        bypass = env.get("no_proxy") or env.get("NO_PROXY")
        env["NO_PROXY"] = env["no_proxy"] = (bypass + "," if bypass else "") + service.HOST
        os.execvpe(args.command[0], args.command, env)


def main():
    os.umask(0o077)
    catalog = json.loads(service.SERVE_JSON.read_bytes())
    cli = argparse.ArgumentParser(prog="deep-mountain", description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    for name, help_text in (("plan", "show the fresh selection offline"),
                            ("build", "prepare and verify a signed local app"),
                            ("install", "install automatic startup on a fresh Mac"),
                            ("start", "start the installed server, or serve in the foreground if unenrolled")):
        cmd = commands.add_parser(name, help=help_text)
        group = cmd.add_mutually_exclusive_group()
        group.add_argument("--model", choices=sorted(set(catalog["models"]) - {catalog["app_default"]}),
                           action="append", default=[], help="add an optional model (repeatable)")
        group.add_argument("--all", action="store_true", help="include every catalog model")
        if name != "plan":
            cmd.add_argument("--identity", metavar="SHA1", help="choose among Apple Development identities")
        if name == "install":
            cmd.add_argument("--tailscale", action="store_true", help="use a dedicated Tailscale Serve node for HTTPS")
    commands.add_parser("status", help="check the installed after-login service")
    commands.add_parser("recover", help="verify an interrupted previous boot before restarting")
    commands.add_parser("stop", aliases=["drain"], help="drain requests and stop the installed worker")
    commands.add_parser("restart", help="drain and restart the installed server")
    change = commands.add_parser("upgrade", allow_abbrev=False, help="prepare, activate and start a stopped installation")
    mode = change.add_mutually_exclusive_group()
    for action, description in (("prepare", "build or verify a separate signed app"),
                                ("activate", "activate and start the prepared release"),
                                ("rollback", "restore the last protected release")):
        mode.add_argument("--" + action, dest="operation", action="store_const", const=action, help=description)
    ask = commands.add_parser("ask", help="ask the running server one question")
    ask.add_argument("--model", choices=sorted(catalog["models"]))
    ask.add_argument("prompt")
    run = commands.add_parser("client", help="run a trusted command with the session's OpenAI environment")
    run.add_argument("command", nargs=argparse.REMAINDER)
    args = cli.parse_args()
    root = Path.home() / ".deep-mountain-app"
    path = root / "session.sock"
    if args.action in ("ask", "client"):
        if args.action == "client" and not args.command:
            cli.error("client requires a command")
        return client(path, args)
    if args.action in ("status", "start", "stop", "drain", "restart"):
        import controller_manage
        if args.action == "status":
            return controller_manage.status()
        if controller_manage.installed():
            if args.action in ("drain", "stop"):
                return controller_manage.drain()
            if args.action == "start" and (args.model or args.all or args.identity is not None):
                cli.error("the installed server uses its enrolled model selection and signing identity")
            check_inputs()
            return controller_manage.start(restart=args.action == "restart")
        if args.action != "start":
            raise ValueError("Automatic startup is not installed. Use Ctrl-C to stop a foreground server.")
    # A terminal closing during preparation must unwind the same locks as Ctrl-C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    signal.signal(signal.SIGHUP, signal.default_int_handler)
    if args.action == "recover":
        import controller_upgrade
        check_inputs()
        return controller_upgrade.request_recovery()
    if args.action == "upgrade":
        check_inputs()
        return upgrade(root, args.operation)
    models = selection(catalog, args.model, args.all)
    check_inputs()
    if args.action == "plan":
        plan = app_plan.plan(models)
        print("Default model  " + plan["default"])
        print("Extra models   " + (", ".join(models[1:]) or "none"))
        print("Context        " + str(plan["ctx"]) + " tokens")
        return
    if args.action == "install":
        import controller_install
        controller_install.preflight(root)
    plan = setup(root, catalog, models if args.model or args.all else None, args.identity)
    if args.action == "install":
        return controller_install.install(root, plan, tailscale=args.tailscale)
    if args.action == "build":
        print("Verified " + ", ".join(plan["models"]))
        return
    print("Starting the signed worker…", flush=True)
    app_trial.run(root / "current" / APP, plan, False,
                  serve=lambda port, token, check: serve(path, plan["default"], port, token, check))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (ValueError, app_worker.Refused, app_lease.LeaseError, service.Problems) as exc:
        sys.exit(str(exc))
    except FileExistsError:
        sys.exit("Setup or service state already exists. Check for an active session before retrying.")
    except RuntimeError:
        sys.exit("Cannot verify the protected service. See serve/controller.md for recovery.")
    except (OSError, KeyError, IndexError, TypeError, subprocess.SubprocessError, http.client.HTTPException) as exc:
        sys.exit(f"Deep Mountain stopped ({type(exc).__name__}). See serve/README.md for prerequisites and recovery.")
