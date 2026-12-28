# ERPNext with the billing app built in. Build from the repository root:
#   docker build -f docker/Dockerfile -t billing4all:dev .
FROM frappe/erpnext:v16.60.0
COPY --chown=frappe:frappe app/billing4all /home/frappe/frappe-bench/apps/billing4all
# The secret is optional: only needed when building behind a proxy that has its own certificate.
RUN --mount=type=secret,id=ca,mode=0444 \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    cd /home/frappe/frappe-bench && env/bin/pip install --no-cache-dir --no-deps -e apps/billing4all && \
    ln -s ../apps/billing4all/billing4all/public assets/billing4all
