# IFCB Dashboard

The IFCB dashboard provides a web interface for interacting with IFCB data, metadata, and imagery.
Users can load raw data and data products such as classification results into the dashboard, where they can be viewed.
In addition, metadata can be uploaded to the dashboard to allow for geospatial referencing / mapping.

## Installation

The dashboard is deployed using Docker. Docker will need to be installed before you can run the dashboard.

To configure the dashboard, copy `dotenv.template` to `.env` and edit the `.env` file with configuration parameters.

Here are the key parameters to edit in that file:

* `PRIMARY_DATA_DIR` refers to where your IFCB data is located on your system.
* `POSTGIS_IMAGE` needs to be configured if you are using Apple Silicon or another ARM-based system; otherwise the default value will work.
* `NGINX_TEMPLATE` allows you to specify an alternative NGINX configuration. Using the default is almost always preferable, as it is suitable for most deployment scenarios.
* `HOST` should be the fully qualified domain name of the computer where you are running the dashboard. The default is `localhost` which is used for testing purposes only.
* `HTTP_PORT` and `HTTPS_PORT` control which ports the dashboard will respond at. The defaults are 80 and 443 and they should work unless you are already running a web service on your computer that is already listening on those ports.

### Security configuration

To run the dashboard, you'll need an SSL certificate (unless you're handling TLS termination in a web proxy, see below). This should be able to be provided by your host organization. If you cannot acquire an SSL certificate, you will need to generate a "self-signed" certificate but that configuration should only be used for testing, because it will give users a security warning in their browsers that strongly encourage them to reject access to the site.

Once you have acquired the certificate and placed the certificate file and key file in appropriate locations on your system, you will need to configure the dashboard to access that certificate using the `SSL_CERT` and `SSL_KEY` parameters in `.env`, using the path to each file.

In addition to SSL, there is a security parameter in the `.env` file called `DJANGO_SECRET_KEY`. You will need to change that parameter and set it to some unique value that can't be easily guessed.

If you're terminating TLS at the web proxy layer you can run ifcbdb in HTTP-only mode by setting `NGINX_TEMPLATE=./nginx.conf.template`.

### Building the image yourself

If you don't want to use the image from Docker Hub (for instance, if you've made modifications) you can build it yourself. Once you build and tag the image from the provided Dockerfile, configure the `IFCBDB_IMAGE` parameter in `.env` to refer to your image tag.

### Local development overrides

For local development, copy `docker-compose.override.yml.template` to `docker-compose.override.yml` and adjust it for your environment (paths, ports). The override file is ignored by git, and Docker Compose automatically merges it with `docker-compose.yml`, building the image from the local Dockerfile, bind-mounting the dashboard source for live reloading, and running the development server. Note that the `!override` tag used in the template requires Docker Compose v2.24 or later. Use `docker compose up --build` to rebuild the image after changing dependencies.

### Developing with uv

The dashboard's dependencies are managed with [uv](https://docs.astral.sh/uv/). Dependencies are declared in `pyproject.toml` and locked in `uv.lock`.

To work on the dashboard outside of Docker, install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run:

```
uv sync
uv run python ifcbdb/manage.py runserver
```

Note that GeoDjango requires GDAL and PROJ system libraries, so running the dashboard with Docker is usually easier.

### Notes on ARM platforms (e.g., Apple Silicon)

Note that as of February 2024 the official postgis image in Docker Hub is currently not available for ARM platforms. An alternate image is provided as an example configuration in `dotenv.template`.

## Running the dashboard

Once you have configured `.env`, you can bring the dashboard up by running `docker-compose up -d` from the directory containing the `.env` and `docker-compose.yml` files.

### Post-installation steps

After starting the dashboard for the first time, you'll need to run the following commands to initialize the dashboard's backend database and files.

```
docker compose exec ifcbdb python manage.py migrate
docker compose exec ifcbdb python manage.py collectstatic
```

### Logging in for the first time

You will need to create a "superuser" account, specifying its username and password. To do that, run this command to create your user and password.

```
docker compose exec ifcbdb python manage.py createsuperuser
```

If you need to create the superuser non-interactively, you can set the `DJANGO_SUPERUSER_PASSWORD` environment variable
([see Django docs](https://docs.djangoproject.com/en/5.0/ref/django-admin/#envvar-DJANGO_SUPERUSER_PASSWORD)).

### Advanced configuration

If you need to set configuration options beyond the available environment variables, you can create a
`local_settings.py` file and set environment variable `LOCAL_SETTINGS` to its path. The file will
be imported at the end of Django's `settings.py`, allowing you to override any previous setting.

## Running the tests

Tests are run from inside the running Docker container using the provided `bin/test.sh` script. Note that
Python dependencies (including django-ninja) exist only in the container, not on your host.

```
bin/test.sh
```

By default this runs the entire Django test suite. Pass an app label or a specific test to run a subset:

```
bin/test.sh dashboard                                              # one app's tests
bin/test.sh api.tests.test_bins.MostRecentBinTests                 # a single test class
bin/test.sh api.tests.test_bins.MostRecentBinTests.test_most_recent_bin  # a single test
```

The script outputs each test as it runs (`-v 2`) but silences the database setup/teardown noise (via a custom
test runner, `ifcbdb.test_runner.QuietDbSetupRunner`).

Tests run against a temporary `test_ifcb` database created from your Postgres settings; your real data is
never touched. To bypass the wrapper script, the equivalent commands are:

```
docker compose exec ifcbdb python manage.py test                          # normal output
docker compose exec ifcbdb python manage.py test -v 2 \
  --testrunner ifcbdb.test_runner.QuietDbSetupRunner                      # quiet setup output
```
