#!/bin/sh
# Gives n8n the workflow and the keys it needs, then starts it. Nothing it has is kept: the workflow
# is the file next to this one, and the answers it has not taken yet are still at the counter.
set -eu
: "${OUTSIDE_KEY:?}" "${OUTSIDE_URL_KEY:?}"
umask 077
node /flows/credentials.cjs > /tmp/credentials.json
n8n import:credentials --input=/tmp/credentials.json
rm /tmp/credentials.json
n8n import:workflow --input=/flows/enquiries.json
n8n publish:workflow --id=counterEnquiries
unset OUTSIDE_KEY OUTSIDE_URL_KEY
exec n8n start
