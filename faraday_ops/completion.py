"""Shell completion scripts, generated from the argument parser itself.

Every subcommand, its help line, every flag it accepts and every enum it takes
are read out of `cli.build_parser()`: the same object `--help` and dispatch use,
so a command cannot appear in one and be missing from the other. The scripts are
plain shell — no runtime helper, no dependency — so a completion install is one
redirect into the shell's completion directory.

Supported shells are named in `SHELLS`; `faraday completion <shell>` prints the
script and nothing else, and the parser rejects any other name.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass

# The installed command name. The checkout is run as `python -m faraday_ops`,
# but completions are for the binary the owner types.
PROGRAM = "faraday"
SHELLS = ("bash", "zsh", "fish")


@dataclass(frozen=True)
class Command:
    """One subcommand as the parser defines it."""

    name: str
    help: str
    flags: tuple[str, ...]
    values: tuple[tuple[str, tuple[str, ...]], ...] = ()


def _subparsers(parser: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    return None


def _enum_values(actions: tuple[argparse.Action, ...]) -> dict[str, tuple[str, ...]]:
    """The one flag->values table: every option backed by argparse choices."""
    found: dict[str, tuple[str, ...]] = {}
    for action in actions:
        choices = getattr(action, "choices", None)
        if not action.option_strings or not choices:
            continue
        values = tuple(str(choice) for choice in choices)
        for option in action.option_strings:
            found[option] = values
    return found


def global_options(
    parser: argparse.ArgumentParser | None = None,
) -> tuple[tuple[str, str], ...]:
    """Top-level options (`--config`, `--version`, `--no-color`, ...) and help."""
    if parser is None:
        from .cli import build_parser

        parser = build_parser()
    options: dict[str, str] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            continue
        text = _one_line(getattr(action, "help", "") or "")
        for option in action.option_strings:
            options.setdefault(option, text)
    return tuple(sorted(options.items()))


def global_values(
    parser: argparse.ArgumentParser | None = None,
) -> dict[str, tuple[str, ...]]:
    """Enum values for top-level flags, from the same parser table."""
    if parser is None:
        from .cli import build_parser

        parser = build_parser()
    actions = tuple(
        action
        for action in parser._actions
        if not isinstance(action, argparse._SubParsersAction)
    )
    return _enum_values(actions)


def _help_lines(sub: argparse._SubParsersAction) -> dict[str, str]:
    """`help=` text per subcommand, as `--help` prints it."""
    helps: dict[str, str] = {}
    for action in getattr(sub, "_choices_actions", ()):  # argparse's own list
        name = getattr(action, "dest", "") or ""
        text = str(getattr(action, "help", "") or "").strip()
        if name and text and text != argparse.SUPPRESS:
            helps[name] = text.splitlines()[0]
    return helps


def survey(parser: argparse.ArgumentParser | None = None) -> tuple[Command, ...]:
    """Every subcommand, with the flags and enum values its parser accepts."""
    if parser is None:
        from .cli import build_parser

        parser = build_parser()
    sub = _subparsers(parser)
    if sub is None:
        return ()
    helps = _help_lines(sub)
    rows = [
        Command(
            name=name,
            help=helps.get(name, ""),
            flags=tuple(
                sorted(
                    {
                        option
                        for action in child._actions
                        for option in action.option_strings
                    }
                )
            ),
            values=tuple(sorted(_enum_values(tuple(child._actions)).items())),
        )
        for name, child in sub.choices.items()
    ]
    return tuple(sorted(rows, key=lambda row: row.name))


def _one_line(text: str) -> str:
    return " ".join(str(text or "").split())


def _bash_value_cases(
    values: dict[str, tuple[str, ...]],
    *,
    indent: str,
    prefix: str = "",
    stop: bool = False,
) -> list[str]:
    """`case` arms that answer a preceding enum flag with its values."""
    lines: list[str] = []
    for flag, choices in sorted(values.items()):
        words = " ".join(f"{prefix}{choice}" for choice in choices)
        lines.extend(
            [
                f"{indent}{flag})",
                f'{indent}    COMPREPLY=( $(compgen -W "{words}" -- "$cur") )',
            ]
        )
        if stop:
            lines.append(f"{indent}    return 0")
        lines.append(f"{indent}    ;;")
    return lines


def _bash(
    commands: tuple[Command, ...],
    options: tuple[tuple[str, str], ...],
    values: dict[str, tuple[str, ...]],
) -> str:
    names = " ".join(row.name for row in commands)
    flags = " ".join(flag for flag, _ in options)
    lines = [
        f"# bash completion for {PROGRAM} -- generated by `{PROGRAM} completion bash`.",
        "# Install for the current user:",
        "#   mkdir -p ~/.local/share/bash-completion/completions",
        f"#   {PROGRAM} completion bash > ~/.local/share/bash-completion/completions/{PROGRAM}",
        f"_{PROGRAM}() {{",
        "    local cur sub i",
        "    COMPREPLY=()",
        '    cur=${COMP_WORDS[COMP_CWORD]}',
        "    sub=",
        "    for ((i = 1; i < COMP_CWORD; i++)); do",
        "        case ${COMP_WORDS[i]} in",
        "            --config)",
        "                i=$((i + 1))",
        "                ;;",
        "            -*) ;;",
        "            *)",
        "                sub=${COMP_WORDS[i]}",
        "                break",
        "                ;;",
        "        esac",
        "    done",
        "    if [[ ${COMP_WORDS[COMP_CWORD-1]} == --config ]]; then",
        '        COMPREPLY=( $(compgen -f -- "$cur") )',
        "        return 0",
        "    fi",
        "    if [[ -z $sub ]]; then",
    ]
    if values:
        lines.append("        case ${COMP_WORDS[COMP_CWORD-1]} in")
        lines.extend(_bash_value_cases(values, indent="            ", stop=True))
        lines.append("        esac")
        lines.append("        case $cur in")
        for flag, choices in sorted(values.items()):
            words = " ".join(f"{flag}={choice}" for choice in choices)
            lines.extend(
                [
                    f"            {flag}=*)",
                    f'                COMPREPLY=( $(compgen -W "{words}" -- "$cur") )',
                    "                return 0",
                    "                ;;",
                ]
            )
        lines.append("        esac")
    lines.extend(
        [
            f'        COMPREPLY=( $(compgen -W "{names} {flags}" -- "$cur") )',
            "        return 0",
            "    fi",
            "    case $sub in",
        ]
    )
    for row in commands:
        if row.name == "help":
            continue
        own_flags = " ".join(row.flags)
        own_values = dict(row.values)
        if own_values:
            lines.extend(
                [
                    f"        {row.name})",
                    "            case ${COMP_WORDS[COMP_CWORD-1]} in",
                ]
            )
            lines.extend(_bash_value_cases(own_values, indent="                "))
            lines.extend(
                [
                    "                *)",
                    f'                    COMPREPLY=( $(compgen -W "{own_flags}" -- "$cur") )',
                    "                    ;;",
                    "            esac",
                    "            ;;",
                ]
            )
        else:
            lines.extend(
                [
                    f"        {row.name})",
                    f'            COMPREPLY=( $(compgen -W "{own_flags}" -- "$cur") )',
                    "            ;;",
                ]
            )
    lines.extend(
        [
            "        help)",
            f'            COMPREPLY=( $(compgen -W "{names}" -- "$cur") )',
            "            ;;",
            "        *)",
            '            COMPREPLY=( $(compgen -f -- "$cur") )',
            "            ;;",
            "    esac",
            "}",
            f"complete -F _{PROGRAM} {PROGRAM}",
            "",
        ]
    )
    return "\n".join(lines)


def _zsh_quote(text: str) -> str:
    """A description that cannot end the `name:help` entry or close the quote."""
    return _one_line(text).replace("\\", "\\\\").replace("'", "'\\''").replace(":", " -")


def _zsh(
    commands: tuple[Command, ...],
    options: tuple[tuple[str, str], ...],
    values: dict[str, tuple[str, ...]],
) -> str:
    flags = " ".join(flag for flag, _ in options)
    lines = [
        f"#compdef {PROGRAM}",
        f"# zsh completion for {PROGRAM} -- generated by `{PROGRAM} completion zsh`.",
        f"# Install: {PROGRAM} completion zsh > \"${{fpath[1]}}/_{PROGRAM}\"",
        f"_{PROGRAM}() {{",
        "    local -a commands",
        "    commands=(",
    ]
    for row in commands:
        help_text = _zsh_quote(row.help)
        lines.append(f"        '{row.name}:{help_text}'")
    lines.extend(
        [
            "    )",
            "    if (( CURRENT == 2 )); then",
            "        _describe -t commands 'faraday command' commands",
            f"        compadd -- {flags}",
            "        return 0",
            "    fi",
        ]
    )
    for flag, choices in sorted(values.items()):
        words = " ".join(choices)
        lines.extend(
            [
                f"    if (( CURRENT == 3 )) && [[ $words[CURRENT-1] == {flag} ]]; then",
                f"        compadd -- {words}",
                "        return 0",
                "    fi",
            ]
        )
    lines.append("    case $words[2] in")
    for row in commands:
        if row.name == "help":
            lines.extend(
                [
                    "        help)",
                    "            _describe -t commands 'faraday command' commands",
                    "            ;;",
                ]
            )
            continue
        own_values = dict(row.values)
        specs = []
        for flag in row.flags:
            if flag in own_values:
                choices = " ".join(own_values[flag])
                specs.append(f"'{flag}:value:({choices})'")
            else:
                specs.append(f"'{flag}'")
        lines.extend(
            [
                f"        {row.name})",
                f"            _arguments -s {' '.join(specs)}",
                "            ;;",
            ]
        )
    lines.extend(
        [
            "        *)",
            "            _files",
            "            ;;",
            "    esac",
            "}",
            f"compdef _{PROGRAM} {PROGRAM}",
            "",
        ]
    )
    return "\n".join(lines)


def _fish_text(text: str) -> str:
    return (
        _one_line(text)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
    )


def _fish(
    commands: tuple[Command, ...],
    options: tuple[tuple[str, str], ...],
    values: dict[str, tuple[str, ...]],
) -> str:
    names = " ".join(row.name for row in commands)
    condition = f"not __fish_seen_subcommand_from {names}"
    lines = [
        f"# fish completion for {PROGRAM} -- generated by `{PROGRAM} completion fish`.",
        f"# Install: {PROGRAM} completion fish > ~/.config/fish/completions/{PROGRAM}.fish",
        f'complete -c {PROGRAM} -n "{condition}" -f',
    ]
    seen_short: set[str] = set()
    for flag, help_text in options:
        description = f' -d "{_fish_text(help_text)}"' if help_text else ""
        # Top-level options are only valid before the subcommand. Valid-after
        # options (help, quiet/verbose, colour) get their own per-command line
        # below, so scoping the global line is what stops a top-level flag such
        # as --config or --version being suggested after a command.
        scope = f' -n "{condition}"'
        if flag.startswith("--"):
            takes_value = " -r" if flag == "--config" or flag in values else ""
            candidates = (
                f' -a "{" ".join(values[flag])}"' if flag in values else ""
            )
            lines.append(
                f"complete -c {PROGRAM}{scope} -l {flag[2:]}{takes_value}{candidates}{description}"
            )
        elif flag.startswith("-") and len(flag) == 2 and flag not in seen_short:
            seen_short.add(flag)
            lines.append(f"complete -c {PROGRAM}{scope} -s {flag[1:]}{description}")
    lines.extend(
        [
            f'complete -c {PROGRAM} -n "__fish_seen_subcommand_from help"'
            f' -a "{row.name}" -d "{_fish_text(row.help)}"'
            for row in commands
        ]
    )
    for row in commands:
        lines.append(
            f'complete -c {PROGRAM} -n "{condition}" -a "{row.name}"'
            f' -d "{_fish_text(row.help)}"'
        )
    for row in commands:
        seen = f"__fish_seen_subcommand_from {row.name}"
        own_values = dict(row.values)
        for flag in row.flags:
            if flag.startswith("--"):
                spec = f"-l {flag[2:]}"
                if flag in own_values:
                    spec += f' -r -a "{" ".join(own_values[flag])}"'
            elif flag.startswith("-") and len(flag) == 2:
                spec = f"-s {flag[1]}"
            else:
                continue
            lines.append(f'complete -c {PROGRAM} -n "{seen}" {spec}')
    lines.append("")
    return "\n".join(lines)


def render(shell: str, parser: argparse.ArgumentParser | None = None) -> str:
    """The completion script for one shell. Unknown names raise ValueError."""
    if shell not in SHELLS:
        raise ValueError(f"unsupported shell {shell!r}; choose from {', '.join(SHELLS)}")
    commands = survey(parser)
    options = global_options(parser)
    values = global_values(parser)
    if shell == "bash":
        return _bash(commands, options, values)
    if shell == "zsh":
        return _zsh(commands, options, values)
    return _fish(commands, options, values)
