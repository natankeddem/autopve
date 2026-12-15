#!/bin/bash
set -x
# Get the PUID and PGID from environment variables (or use default values 1000 if not set)
PUID=${PUID:-1000}
PGID=${PGID:-1000}

# Check if the provided PUID and PGID are non-empty, numeric values; otherwise, assign default values.
if ! [[ "$PUID" =~ ^[0-9]+$ ]]; then
  PUID=1000
fi
if ! [[ "$PGID" =~ ^[0-9]+$ ]]; then
  PGID=1000
fi
# Check if the specified group with PGID exists, if not, create it. If the
# appgroup name already exists with another GID (e.g. after changing PGID on
# restart), move it instead of failing to create a duplicate name.
if ! getent group "$PGID" >/dev/null; then
  if getent group appgroup >/dev/null; then
    groupmod --gid "$PGID" appgroup
  else
    groupadd --gid "$PGID" appgroup
  fi
fi
# Create the user if it doesn't already exist and no system user owns PUID;
# otherwise keep appuser's UID/GID in sync with the requested PUID/PGID.
if ! id -u appuser >/dev/null 2>&1; then
  if ! getent passwd "$PUID" >/dev/null; then
    useradd --create-home --shell /bin/bash --uid "$PUID" --gid "$PGID" appuser
  fi
else
  if [ "$(id -u appuser)" != "$PUID" ] && ! getent passwd "$PUID" >/dev/null; then
    usermod --uid "$PUID" appuser
  fi
  if [ "$(id -g appuser)" != "$PGID" ]; then
    usermod --gid "$PGID" appuser
  fi
fi
# Make matplotlib cache folder.
mkdir -p /app/mpl
# Make the user the owner of the app directory. Use numeric IDs so an
# existing group with this GID (e.g. root/users/nogroup) does not break chown.
chown -R "$PUID:$PGID" /app
# Copy the default .bashrc file to the appuser home directory.
mkdir -p /home/appuser/.ssh
cp /etc/skel/.bashrc /home/appuser/.bashrc
chown -R "$PUID:$PGID" /home/appuser
export HOME=/home/appuser
# Set permissions on font directories.
if [ -d "/usr/share/fonts" ]; then
  chmod -R 777 /usr/share/fonts
fi
if [ -d "/var/cache/fontconfig" ]; then
  chmod -R 777 /var/cache/fontconfig
fi
if [ -d "/usr/local/share/fonts" ]; then
  chmod -R 777 /usr/local/share/fonts
fi

# Switch to appuser and execute the Docker CMD or passed in command-line arguments.
# Using setpriv let's it run as PID 1 which is required for proper signal handling (similar to gosu/su-exec).
exec setpriv --reuid="$PUID" --regid="$PGID" --init-groups "$@"
