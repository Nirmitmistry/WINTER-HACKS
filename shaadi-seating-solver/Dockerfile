# Immutable AWS Lambda Python 3.12 ARM64 base image version.
FROM --platform=linux/arm64 public.ecr.aws/lambda/python:3.12.2026.12.15.17-arm64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY solver/requirements.lock /tmp/requirements.lock
RUN python -m pip install --no-cache-dir --only-binary=:all: \
    --target "${LAMBDA_TASK_ROOT}" \
    -r /tmp/requirements.lock \
    && rm -f /tmp/requirements.lock

COPY solver/application.py "${LAMBDA_TASK_ROOT}/application.py"
COPY solver/handlers/ "${LAMBDA_TASK_ROOT}/handlers/"
COPY solver/seating/ "${LAMBDA_TASK_ROOT}/seating/"

CMD ["handlers.api.lambda_handler"]
