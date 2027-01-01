#!/bin/sh
# start of the demo service: the seed changes nothing when there are orders already
set -e
python manage.py migrate --noinput
python manage.py seed
exec gunicorn config.wsgi --threads 4
