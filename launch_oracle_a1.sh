#!/bin/bash
#
# launch_oracle_a1.sh
# Reusable script to launch a VM.Standard.A1.Flex (Always Free Ampere) instance
# using your existing VCN (scalp_edge_vcn).
#
# Why this script?
# The A1.Flex shape frequently reports "Out of capacity" in all ADs.
# This script will keep trying (across ADs + retries) until it succeeds.
#
# Usage:
#   1. Install & configure OCI CLI (see instructions below)
#   2. Edit the variables at the top of this file (especially SSH key and VCN name)
#   3. chmod +x launch_oracle_a1.sh
#   4. ./launch_oracle_a1.sh
#
#   Run it again later if it fails with capacity error — it will keep trying.
#
# After success:
#   - Note the Public IP printed at the end
#   - ssh ubuntu@<PUBLIC_IP>
#   - Then run ./deploy_oracle.sh on the new instance

set -e

############################
# === EDIT THESE VALUES === #
############################

# Your SSH public key (the .pub file)
SSH_PUB_KEY="${HOME}/.ssh/id_ed25519.pub"

# VCN name you already created 
VCN_NAME="scalp_edge_vcn"  # confirmed from listing (was using unsupported lower() before)

# Instance name
INSTANCE_NAME="scalp-edge-scanner"

# How many OCPUs / RAM to request (Always Free max is 4 OCPU / 24GB)
OCPUS=4
MEMORY_GB=24

# Display name prefix for the instance
DISPLAY_NAME="scalp-edge-$(date +%Y%m%d-%H%M)"

# Compartment to use (leave empty to use your tenancy root compartment)
# If you created the VCN in a specific compartment, put its OCID here.
COMPARTMENT_ID=""

# Region (leave empty to use the one in your OCI config)
# Example: us-ashburn-1 , eu-frankfurt-1 , etc. Must match where your VCN lives.
# 
# IMPORTANT: The console shows friendly names like "US East (Ashburn)".
# For CLI you must use the region ID like "us-ashburn-1".
# 
# How to find the exact one for your VCN:
# 1. Go to Networking > Virtual cloud networks
# 2. Click your VCN
# 3. Click the region name in the TOP RIGHT
# 4. The highlighted one with code (us-ashburn-1 or us-ashburn-2) is what you need.
REGION="us-ashburn-1"   # Change if your VCN is in us-ashburn-2

# Max number of full retry cycles (across all ADs)
MAX_CYCLES=100

# Seconds to sleep between attempts
SLEEP_SECONDS=30

############################
# END OF EDITABLE SECTION  #
############################

echo "=== Oracle Cloud A1.Flex Launch Script (retry-friendly) ==="
echo "Target VCN: $VCN_NAME"
echo "Shape: VM.Standard.A1.Flex (${OCPUS} OCPU / ${MEMORY_GB}GB)"
echo ""
echo "To run in background on Mac (prevents sleep) and capture output:"
echo "  caffeinate -i nohup ./launch_oracle_a1.sh > launch_oracle_a1.log 2>&1 &"
echo ""
echo "Then monitor with (in another terminal):"
echo "  tail -f launch_oracle_a1.log"
echo ""
echo "Press Ctrl-C here to stop if running in foreground."
echo ""

# Quick verification that config is valid
USER_ID=$(grep -i '^user' ~/.oci/config | head -1 | sed 's/.*= *//;s/ *$//')
echo "Using User ID from config: $USER_ID"
if ! oci iam user get --user-id "$USER_ID" > /dev/null 2>&1; then
    echo "ERROR: OCI CLI cannot authenticate."
    echo ""
    echo "This almost always means the API signing PUBLIC KEY has not been added to your user in the Oracle Console yet."
    echo ""
    echo "=== FIX (do this now) ==="
    echo "1. Go to the OCI Console"
    echo "2. Click your Profile icon (top right) → User Settings"
    echo "3. On the left: API Keys → 'Add API Key'"
    echo "4. Choose 'Paste public key' and paste the ENTIRE content below:"
    echo ""
    cat ~/.oci/oci_api_key_public.pem
    echo ""
    echo "5. Click Add"
    echo ""
    echo "6. Wait 30-60 seconds, then re-run this script."
    echo ""
    echo "Fingerprint from your config (for reference): $(grep fingerprint= ~/.oci/config | cut -d= -f2)"
    echo ""
    echo "Alternative one-liner to verify after adding the key:"
    echo "  USER_ID=\$(grep '^user=' ~/.oci/config | head -1 | cut -d= -f2 | tr -d ' ')"
    echo "  oci iam user get --user-id \$USER_ID"
    exit 1
fi
echo "OCI CLI config looks good."
echo "Note: If you see transient 401s, wait 30s and re-run the script (key propagation)."
echo ""

# Ensure OCI CLI is available
if ! command -v oci &> /dev/null; then
    echo "ERROR: OCI CLI not found."
    echo "Install it first:"
    echo "  macOS: brew install oci-cli"
    echo "  or:    bash -c \"\$(curl -L https://raw.githubusercontent.com/oracle/oci-cli/master/scripts/install/install.sh)\""
    echo "Then run: oci setup config"
    exit 1
fi

# Build auth/region flags
AUTH_FLAGS=""
if [ -n "$REGION" ]; then
    AUTH_FLAGS="--region $REGION"
fi

# Determine compartment
if [ -z "$COMPARTMENT_ID" ]; then
    echo "No COMPARTMENT_ID set — using tenancy OCID (root) from config..."
    COMPARTMENT_ID=$(grep -i '^tenancy' ~/.oci/config | head -1 | sed 's/.*= *//;s/ *$//')
fi
echo "Using compartment (tenancy): $COMPARTMENT_ID"

# Find VCN
echo "Looking for VCN named '$VCN_NAME'..."
VCN_ID=$(oci network vcn list --compartment-id "$COMPARTMENT_ID" $AUTH_FLAGS \
    --query "data[?\"display-name\" == '$VCN_NAME'].id | [0]" --raw-output 2>/dev/null || echo "null")

if [ -z "$VCN_ID" ] || [ "$VCN_ID" == "null" ]; then
    echo "ERROR: Could not find VCN named '$VCN_NAME'"
    echo "Available VCNs:"
    oci network vcn list --compartment-id "$COMPARTMENT_ID" $AUTH_FLAGS --query 'data[*].{"name":"display-name","id":id}' --output table 2>/dev/null || echo "(could not list, check auth)"
    exit 1
fi
echo "Found VCN: $VCN_ID"

# Find public subnet in that VCN
echo "Looking for a public subnet in the VCN..."
SUBNET_ID=$(oci network subnet list --compartment-id "$COMPARTMENT_ID" --vcn-id "$VCN_ID" $AUTH_FLAGS \
    --query 'data[?contains("display-name", `public`) || "prohibit-public-ip-on-vnic" == `false`].id | [0]' --raw-output)

if [ -z "$SUBNET_ID" ] || [ "$SUBNET_ID" == "null" ]; then
    # Fallback: just take the first subnet
    SUBNET_ID=$(oci network subnet list --compartment-id "$COMPARTMENT_ID" --vcn-id "$VCN_ID" $AUTH_FLAGS \
        --query 'data[0].id' --raw-output)
fi

if [ -z "$SUBNET_ID" ] || [ "$SUBNET_ID" == "null" ]; then
    echo "ERROR: Could not find any subnet in the VCN"
    exit 1
fi
echo "Using subnet: $SUBNET_ID"

# Verify SSH key
if [ ! -f "$SSH_PUB_KEY" ]; then
    echo "ERROR: SSH public key not found at $SSH_PUB_KEY"
    echo "Generate one with: ssh-keygen -t ed25519"
    exit 1
fi
echo "Using SSH key: $SSH_PUB_KEY"

# Get latest Ubuntu 24.04 aarch64 image (for Ampere)
echo "Finding latest Canonical Ubuntu 24.04 aarch64 image..."
IMAGE_ID=$(oci compute image list --compartment-id "$COMPARTMENT_ID" $AUTH_FLAGS \
    --operating-system "Canonical Ubuntu" --operating-system-version "24.04" --all \
    --query 'data[?contains("display-name", `aarch64`)].id | [0]' --raw-output)

if [ -z "$IMAGE_ID" ] || [ "$IMAGE_ID" == "null" ]; then
    echo "Trying broader search for any recent Ubuntu aarch64..."
    IMAGE_ID=$(oci compute image list --compartment-id "$COMPARTMENT_ID" $AUTH_FLAGS \
        --operating-system "Canonical Ubuntu" --all \
        --query 'data[?contains("display-name", `aarch64`) && contains("display-name", `24.04`)].id | [0]' --raw-output)
fi

if [ -z "$IMAGE_ID" ] || [ "$IMAGE_ID" == "null" ]; then
    echo "ERROR: Could not find a suitable Ubuntu 24.04 aarch64 image."
    echo "You can find one manually in the console (Images) and set IMAGE_ID in this script."
    exit 1
fi
echo "Using image: $IMAGE_ID"

# Get availability domains
echo "Getting availability domains..."
AD_LIST=$(oci iam availability-domain list --compartment-id "$COMPARTMENT_ID" $AUTH_FLAGS \
    --query 'data[*].name' --raw-output | python3 -c "
import sys, json, re
names = json.load(sys.stdin)
clean = ' '.join(re.sub(r'^\s+', '', n) for n in names)
print(clean)
" 2>/dev/null || oci iam availability-domain list --compartment-id "$COMPARTMENT_ID" $AUTH_FLAGS \
    --query 'data[*].name' --raw-output | tr -d '\n[] ",' | sed 's/,/ /g')

if [ -z "$AD_LIST" ]; then
    echo "ERROR: Could not list availability domains"
    exit 1
fi
echo "Availability domains: $AD_LIST"

# Function to try launching
try_launch() {
    local AD="$1"
    echo ""
    echo ">>> Trying $AD ..."
    echo "    Submitting launch request and waiting for RUNNING state..."
    echo "    (This usually takes 3-10 minutes. Monitor in another terminal if you want.)"

    # Use shape-config for flexible shape
    SHAPE_CONFIG="{\"ocpus\": ${OCPUS}, \"memoryInGBs\": ${MEMORY_GB}}"

    set +e
    OUTPUT=$(oci compute instance launch \
        --availability-domain "$AD" \
        --compartment-id "$COMPARTMENT_ID" \
        $AUTH_FLAGS \
        --shape "VM.Standard.A1.Flex" \
        --shape-config "$SHAPE_CONFIG" \
        --image-id "$IMAGE_ID" \
        --subnet-id "$SUBNET_ID" \
        --assign-public-ip true \
        --display-name "$DISPLAY_NAME" \
        --ssh-authorized-keys-file "$SSH_PUB_KEY" \
        --wait-for-state RUNNING \
        --wait-interval-seconds 10 \
        2>&1)
    EXIT_CODE=$?
    set -e

    if [ $EXIT_CODE -eq 0 ]; then
        echo "✅ SUCCESS in $AD!"
        echo "$OUTPUT" | grep -E "(public-ip|id:|display-name)" || echo "$OUTPUT"
        INSTANCE_ID=$(echo "$OUTPUT" | grep -o 'ocid1.instance[^"]*' | head -1)
        if [ -n "$INSTANCE_ID" ]; then
            echo ""
            echo "Instance OCID: $INSTANCE_ID"
            echo "To get public IP later: oci compute instance list-vnics --instance-id $INSTANCE_ID --query 'data[0].\"public-ip\"' --raw-output"
        fi
        return 0
    else
        if echo "$OUTPUT" | grep -qi "out of capacity\|capacity\|host capacity"; then
            echo "❌ Out of capacity in $AD"
        else
            echo "❌ Failed in $AD"
            echo "$OUTPUT" | tail -5
        fi
        return 1
    fi
}

# Main retry loop
CYCLE=1
while [ $CYCLE -le $MAX_CYCLES ]; do
    echo ""
    echo "========== Attempt cycle $CYCLE / $MAX_CYCLES =========="

    for AD in $AD_LIST; do
        if try_launch "$AD"; then
            echo ""
            echo "🎉 Instance launched successfully!"
            echo "Next steps after you can SSH:"
            echo "  ssh ubuntu@<PUBLIC-IP>"
            echo "  cd scalp_edge"
            echo "  ./deploy_oracle.sh"
            exit 0
        fi
        sleep 5
    done

    echo "All ADs tried in cycle $CYCLE. Sleeping $SLEEP_SECONDS seconds before next attempt..."
    sleep $SLEEP_SECONDS
    CYCLE=$((CYCLE + 1))
done

echo "Reached max cycles without success. Capacity may be very tight right now."
echo "Tip: Try a different region, or run the script again later (capacity frees up)."
exit 1
