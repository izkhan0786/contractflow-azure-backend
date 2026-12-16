targetScope = 'resourceGroup'

param prefix string
param location string = resourceGroup().location
param deployApp bool = true
param image string
param registryServer string
param environmentId string
param runtimeIdentityId string
param runtimeClientId string
param migrationIdentityId string
param migrationClientId string
param keyVaultUrl string
param storageUrl string
param searchUrl string
param openaiUrl string
param ocrUrl string
param entraTenantId string = tenant().tenantId
param entraAudience string
param graphEnabled bool = false
param graphSources object = {}
param corsOrigins array = []
@minValue(1)
@maxValue(5)
param workerReplicas int = 1

var sharedEnv = [
  { name: 'MODE', value: 'azure' }
  { name: 'KEY_VAULT_URL', value: keyVaultUrl }
  { name: 'STORAGE_ACCOUNT_URL', value: storageUrl }
  { name: 'SEARCH_ENDPOINT', value: searchUrl }
  { name: 'OPENAI_ENDPOINT', value: openaiUrl }
  { name: 'DOCUMENT_INTELLIGENCE_ENDPOINT', value: ocrUrl }
  { name: 'ENTRA_TENANT_ID', value: entraTenantId }
  { name: 'ENTRA_AUDIENCE', value: entraAudience }
  { name: 'GRAPH_ENABLED', value: string(graphEnabled) }
  { name: 'GRAPH_SOURCES', value: string(graphSources) }
  { name: 'CORS_ORIGINS', value: string(corsOrigins) }
]

resource migration 'Microsoft.App/jobs@2024-03-01' = {
  name: '${prefix}-migration'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${migrationIdentityId}': {} }
  }
  properties: {
    environmentId: environmentId
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 900
      replicaRetryLimit: 1
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: [{ server: registryServer, identity: migrationIdentityId }]
    }
    template: {
      containers: [
        {
          name: 'migration'
          image: image
          command: ['python', '-m', 'app.deploy']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: concat(sharedEnv, [
            { name: 'MANAGED_IDENTITY_CLIENT_ID', value: migrationClientId }
            { name: 'DATABASE_SECRET_NAME', value: 'migration-database-url' }
            { name: 'WORKER_ENABLED', value: 'false' }
          ])
        }
      ]
    }
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = if (deployApp) {
  name: '${prefix}-api'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${runtimeIdentityId}': {} }
  }
  properties: {
    managedEnvironmentId: environmentId
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
      registries: [{ server: registryServer, identity: runtimeIdentityId }]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: image
          resources: { cpu: json('1.0'), memory: '2Gi' }
          env: concat(sharedEnv, [
            { name: 'MANAGED_IDENTITY_CLIENT_ID', value: runtimeClientId }
            { name: 'DATABASE_SECRET_NAME', value: 'database-url' }
            { name: 'WORKER_ENABLED', value: 'false' }
          ])
          probes: [
            {
              type: 'Liveness'
              httpGet: { path: '/health/live', port: 8000, scheme: 'HTTP' }
              initialDelaySeconds: 10
              periodSeconds: 15
            }
            {
              type: 'Readiness'
              httpGet: { path: '/health/ready', port: 8000, scheme: 'HTTP' }
              initialDelaySeconds: 10
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 5
        rules: [{ name: 'http', http: { metadata: { concurrentRequests: '20' } } }]
      }
    }
  }
}

resource worker 'Microsoft.App/containerApps@2024-03-01' = if (deployApp) {
  name: '${prefix}-worker'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${runtimeIdentityId}': {} }
  }
  properties: {
    managedEnvironmentId: environmentId
    configuration: {
      activeRevisionsMode: 'Single'
      registries: [{ server: registryServer, identity: runtimeIdentityId }]
    }
    template: {
      containers: [
        {
          name: 'worker'
          image: image
          command: ['python', '-m', 'app.worker']
          resources: { cpu: json('1.0'), memory: '2Gi' }
          env: concat(sharedEnv, [
            { name: 'MANAGED_IDENTITY_CLIENT_ID', value: runtimeClientId }
            { name: 'DATABASE_SECRET_NAME', value: 'database-url' }
            { name: 'WORKER_ENABLED', value: 'false' }
          ])
        }
      ]
      scale: {
        minReplicas: workerReplicas
        maxReplicas: workerReplicas
      }
    }
  }
}

output apiUrl string = deployApp ? 'https://${app!.properties.configuration.ingress.fqdn}' : ''
output migrationJob string = migration.name
output workerName string = deployApp ? worker!.name : ''
