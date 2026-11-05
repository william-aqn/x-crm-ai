#!/bin/sh
# Existing Compose deployments enter here. Apply the owner's saved choice before Hindsight initializes.
exec python3 /opt/x-crm-ai/model_settings.py "$@"
