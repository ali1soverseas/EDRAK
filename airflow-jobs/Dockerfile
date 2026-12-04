# Airflow for EDRAK's scheduled jobs (nightly golden evaluation).
# EDRAK's evaluation code runs in its own virtualenv (/opt/airflow/edrak-venv) so its packages
# never clash with Airflow's. The EDRAK project folder is mounted at /opt/edrak at run time.
FROM apache/airflow:2.10.5-python3.12

USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*

USER airflow
COPY requirements-evaluation.txt /tmp/requirements-evaluation.txt
RUN python -m venv /opt/airflow/edrak-venv \
 && /opt/airflow/edrak-venv/bin/pip install --no-cache-dir --upgrade pip \
 && /opt/airflow/edrak-venv/bin/pip install --no-cache-dir \
      --extra-index-url https://download.pytorch.org/whl/cpu \
      -r /tmp/requirements-evaluation.txt

# The project is bind-mounted from Windows; let git read its branch/commit for the run labels.
RUN git config --global --add safe.directory /opt/edrak
