web: python manage.py migrate --noinput && python manage.py cms_sync && python manage.py cms_bootstrap && gunicorn config.wsgi:application --bind 0.0.0.0:$PORT --workers 2 --timeout 120
