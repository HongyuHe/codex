rm -f -- "${BASH_SOURCE[0]}"
[[ -f /etc/bash.bashrc ]] && source /etc/bash.bashrc
[[ -f ~/.bashrc ]] && source ~/.bashrc
exec 9>&2
if command -v vtysh >/dev/null 2>&1; then
    capability=$(vtysh --twinet-collection-version 2>/dev/null) || capability=unsupported
    [[ $capability == 1 ]] || capability=unsupported
else
    capability=absent
fi
printf '\033]777;twinet=@NONCE@;capability;vtysh;%s\007' "$capability" >&9
unset capability
export TWINET_COLLECTION_NONCE=@NONCE@ TWINET_COLLECTION_FD=9
HISTCONTROL=
HISTIGNORE=
set -o history

course_command_started() {
    local line dir
    line=$(HISTTIMEFORMAT= builtin history 1 | sed -E '1s/^[[:space:]]*[0-9]+[[:space:]]{2}//')
    line=$(printf '%s' "$line" | base64 | tr -d '\n')
    dir=$(printf '%s' "$PWD" | base64 | tr -d '\n')
    printf '\033]777;twinet=@NONCE@;start;%s;%s\007' "$line" "$dir" >&9
}

course_command_ended() {
    printf '\033]777;twinet=@NONCE@;end;%s\007' "$1" >&9
}

PS0='$(course_command_started)'
PROMPT_COMMAND='course_command_ended "$?"'
printf '\033]777;twinet=@NONCE@;ready\007' >&9
