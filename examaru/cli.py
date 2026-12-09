"""Command line interface: `examaru <command>`."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from sqlalchemy import select


def _read_password(args: argparse.Namespace) -> str:
    if getattr(args, "password_stdin", False):
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Passwort: ")
    second = getpass.getpass("Passwort wiederholen: ")
    if first != second:
        raise SystemExit("Passwörter stimmen nicht überein")
    return first


def cmd_import(args: argparse.Namespace) -> int:
    from examaru.db import session_scope
    from examaru.importer import ImportFailed, format_report, import_questions
    from examaru.models import Exam

    status = 0
    for file in args.files:
        path = Path(file)
        try:
            data = path.read_bytes()
        except OSError as exc:
            print(f"{path}: {exc}", file=sys.stderr)
            status = 1
            continue
        partial = None if args.partial is None else args.partial
        try:
            with session_scope() as session:
                imp = import_questions(session, data, filename=path.name, exam_code=args.exam,
                                       is_partial=partial, source="cli")
                exam = session.get(Exam, imp.exam_id)
                print(format_report(imp, exam.code if exam else "?"))
                if imp.count_errors:
                    status = 2
        except ImportFailed as exc:
            print(f"{path}: Import fehlgeschlagen: {exc}", file=sys.stderr)
            status = 1
    return status


def cmd_user_create(args: argparse.Namespace) -> int:
    from examaru.auth import UserError, create_user
    from examaru.db import session_scope

    password = _read_password(args)
    try:
        with session_scope() as session:
            user = create_user(session, args.username, password, is_admin=args.admin)
            print(f"Benutzer '{user.username}' angelegt" + (" (Admin)" if user.is_admin else ""))
    except UserError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def cmd_user_passwd(args: argparse.Namespace) -> int:
    from examaru.auth import UserError, get_user_by_name, set_password
    from examaru.db import session_scope

    password = _read_password(args)
    try:
        with session_scope() as session:
            user = get_user_by_name(session, args.username)
            if user is None:
                print(f"Benutzer '{args.username}' nicht gefunden", file=sys.stderr)
                return 1
            set_password(user, password)
            print("Passwort geändert")
    except UserError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def cmd_user_set(args: argparse.Namespace) -> int:
    from examaru.auth import get_user_by_name
    from examaru.db import session_scope

    with session_scope() as session:
        user = get_user_by_name(session, args.username)
        if user is None:
            print(f"Benutzer '{args.username}' nicht gefunden", file=sys.stderr)
            return 1
        if args.admin is not None:
            user.is_admin = args.admin
        if args.active is not None:
            user.is_active = args.active
        print(f"{user.username}: admin={user.is_admin} aktiv={user.is_active}")
    return 0


def cmd_user_list(args: argparse.Namespace) -> int:
    from examaru.db import session_scope
    from examaru.models import User

    with session_scope() as session:
        for user in session.scalars(select(User).order_by(User.username)):
            flags = []
            if user.is_admin:
                flags.append("admin")
            if not user.is_active:
                flags.append("deaktiviert")
            print(f"{user.username}" + (f" ({', '.join(flags)})" if flags else ""))
    return 0


def cmd_images_fetch(args: argparse.Namespace) -> int:
    from examaru.images import fetch_images_cli

    return fetch_images_cli(exam=args.exam, retry_errors=args.retry_errors, force=args.force,
                            limit=args.limit, cache_dir=args.cache, media_id=args.media_id)


def cmd_scrape(args: argparse.Namespace) -> int:
    from examaru.scrape import scrape_cli

    return scrape_cli(args.provider, args.exams, continue_incomplete=not args.stop_incomplete,
                      do_import=not args.no_import, fetch_data=not args.no_data,
                      refresh_listing=args.refresh_listing)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="examaru", description="exaMaru Verwaltung")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("import", help="Scraper-JSON importieren")
    p.add_argument("files", nargs="+", help="eine oder mehrere '<EXAM> questions.json'")
    p.add_argument("--exam", help="Prüfungscode (Standard: aus Daten bzw. Dateiname)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--partial", dest="partial", action="store_true", default=None,
                   help="partielle Datei: fehlende Fragen nicht archivieren")
    g.add_argument("--full", dest="partial", action="store_false",
                   help="vollständige Datei, auch wenn der Name 'partial' enthält")
    p.set_defaults(func=cmd_import)

    users = sub.add_parser("user", help="Benutzer verwalten").add_subparsers(dest="user_cmd", required=True)
    p = users.add_parser("create", help="Benutzer anlegen")
    p.add_argument("username")
    p.add_argument("--admin", action="store_true")
    p.add_argument("--password-stdin", action="store_true", help="Passwort von stdin lesen")
    p.set_defaults(func=cmd_user_create)
    p = users.add_parser("passwd", help="Passwort setzen")
    p.add_argument("username")
    p.add_argument("--password-stdin", action="store_true")
    p.set_defaults(func=cmd_user_passwd)
    p = users.add_parser("set", help="Rolle/Status ändern")
    p.add_argument("username")
    p.add_argument("--admin", dest="admin", action="store_true", default=None)
    p.add_argument("--no-admin", dest="admin", action="store_false")
    p.add_argument("--active", dest="active", action="store_true", default=None)
    p.add_argument("--inactive", dest="active", action="store_false")
    p.set_defaults(func=cmd_user_set)
    p = users.add_parser("list", help="Benutzer auflisten")
    p.set_defaults(func=cmd_user_list)

    images = sub.add_parser("images", help="Bilder").add_subparsers(dest="images_cmd", required=True)
    p = images.add_parser("fetch", help="Bilder von den Original-URLs nachladen")
    p.add_argument("--exam", help="nur diese Prüfung")
    p.add_argument("--retry-errors", action="store_true", help="fehlgeschlagene erneut versuchen")
    p.add_argument("--force", action="store_true", help="alle Fragen erneut prüfen")
    p.add_argument("--limit", type=int, help="höchstens N Fragen")
    p.add_argument("--media-id", metavar="ID",
                   help="Medien-ID der Prüfung setzen (Ordner …/exam-media/<ID>/, braucht --exam)")
    p.add_argument("--cache", metavar="DIR",
                   help="Seiten aus dem Scraper-Cache (.examtopics_cache) lesen statt neu laden")
    p.set_defaults(func=cmd_images_fetch)

    p = sub.add_parser("scrape", help="Prüfung von ExamTopics scrapen, importieren, Daten nachladen")
    p.add_argument("provider", help="Anbieter wie auf ExamTopics, z. B. microsoft, amazon")
    p.add_argument("exams", nargs="+", metavar="exam",
                   help="ein oder mehrere Prüfungscodes, z. B. SC-300 SC-401 (nacheinander)")
    p.add_argument("--refresh-listing", action="store_true",
                   help="Diskussionsseiten neu laden statt aus dem Cache (findet neue Fragen)")
    p.add_argument("--no-import", action="store_true", help="nur scrapen, nicht importieren")
    p.add_argument("--no-data", action="store_true",
                   help="nach dem Import keine Bilder/E-Mail-Adressen nachladen")
    p.add_argument("--stop-incomplete", action="store_true",
                   help="bei unvollständiger Seitensuche keine Fragen laden")
    p.set_defaults(func=cmd_scrape)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
