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
COPY solver/aws_config.py "${LAMBDA_TASK_ROOT}/aws_config.py"
COPY solver/aws_repository.py "${LAMBDA_TASK_ROOT}/aws_repository.py"
COPY solver/aws_runtime.py "${LAMBDA_TASK_ROOT}/aws_runtime.py"
COPY solver/aws_snapshot_store.py "${LAMBDA_TASK_ROOT}/aws_snapshot_store.py"
COPY solver/cloud_http.py "${LAMBDA_TASK_ROOT}/cloud_http.py"
COPY solver/durable_store.py "${LAMBDA_TASK_ROOT}/durable_store.py"
COPY solver/identity.py "${LAMBDA_TASK_ROOT}/identity.py"
COPY solver/service.py "${LAMBDA_TASK_ROOT}/service.py"
COPY solver/snapshot_store.py "${LAMBDA_TASK_ROOT}/snapshot_store.py"
COPY solver/workflow.py "${LAMBDA_TASK_ROOT}/workflow.py"
COPY solver/workflow_engine.py "${LAMBDA_TASK_ROOT}/workflow_engine.py"
COPY solver/handlers/ "${LAMBDA_TASK_ROOT}/handlers/"
COPY solver/seating/ "${LAMBDA_TASK_ROOT}/seating/"

CMD ["handlers.api.lambda_handler"]
