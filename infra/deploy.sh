set -euo pipefail

: "${AZURE_RESOURCE_GROUP:?}"
: "${AZURE_PREFIX:?}"
: "${ENTRA_AUDIENCE:?}"
: "${IMAGE_TAG:?}"

outputs=$(az deployment group show --resource-group "$AZURE_RESOURCE_GROUP" --name review-foundation --query properties.outputs -o json)
read_output() {
    jq -er --arg key "$1" '.[$key].value' <<< "$outputs"
}
registry=$(read_output registryName)
server=$(read_output registryServer)
image="$server/document-review:$IMAGE_TAG"
az acr login --name "$registry"
docker build --pull --tag "$image" .
docker push "$image"

graph_sources=${GRAPH_SOURCES:-'{}'}
cors_origins=${CORS_ORIGINS:-'[]'}
parameters=(
    "prefix=$AZURE_PREFIX"
    "image=$image"
    "registryServer=$server"
    "environmentId=$(read_output environmentId)"
    "runtimeIdentityId=$(read_output runtimeIdentityId)"
    "runtimeClientId=$(read_output runtimeClientId)"
    "migrationIdentityId=$(read_output migrationIdentityId)"
    "migrationClientId=$(read_output migrationClientId)"
    "keyVaultUrl=$(read_output keyVaultUrl)"
    "storageUrl=$(read_output storageUrl)"
    "searchUrl=$(read_output searchUrl)"
    "openaiUrl=$(read_output openaiUrl)"
    "ocrUrl=$(read_output ocrUrl)"
    "entraAudience=$ENTRA_AUDIENCE"
    "graphEnabled=${GRAPH_ENABLED:-false}"
    "graphSources=$graph_sources"
    "corsOrigins=$cors_origins"
    "workerReplicas=${WORKER_REPLICAS:-1}"
)
az deployment group create --resource-group "$AZURE_RESOURCE_GROUP" --name review-job --template-file infra/application.bicep --parameters "${parameters[@]}" deployApp=false --only-show-errors -o none
job="$AZURE_PREFIX-migration"
execution=$(az containerapp job start --resource-group "$AZURE_RESOURCE_GROUP" --name "$job" --query name -o tsv)
for attempt in $(seq 1 120); do
    status=$(az containerapp job execution show --resource-group "$AZURE_RESOURCE_GROUP" --name "$job" --job-execution-name "$execution" --query properties.status -o tsv)
    if [[ "$status" == "Succeeded" ]]; then
        az deployment group create --resource-group "$AZURE_RESOURCE_GROUP" --name review-application --template-file infra/application.bicep --parameters "${parameters[@]}" deployApp=true --only-show-errors --query properties.outputs.apiUrl.value -o tsv
        exit 0
    fi
    if [[ "$status" == "Failed" ]]; then
        echo "Migration job failed" >&2
        exit 1
    fi
    sleep 10
done
echo "Migration job timed out" >&2
exit 1
