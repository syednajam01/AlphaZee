@description('Globally unique name for a new storage account dedicated to catalog media.')
param accountName string

@description('Object ID of the production VM managed identity.')
param workerPrincipalId string

param location string = resourceGroup().location
param storefrontOrigin string = 'https://alphazee.tech'

resource account 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: accountName
  location: location
  kind: 'StorageV2'
  sku: {
    name: 'Standard_LRS'
  }
  properties: {
    accessTier: 'Hot'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource blobs 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: account
  name: 'default'
  properties: {
    cors: {
      corsRules: [
        {
          allowedOrigins: [storefrontOrigin]
          allowedMethods: ['PUT']
          allowedHeaders: ['content-type', 'x-ms-version', 'x-ms-client-request-id']
          exposedHeaders: ['ETag']
          maxAgeInSeconds: 3600
        }
      ]
    }
  }
}

resource originals 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobs
  name: 'catalog-originals'
  properties: {
    publicAccess: 'None'
  }
}

resource renditions 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobs
  name: 'catalog-renditions'
  properties: {
    publicAccess: 'None'
  }
}

var delegator = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'db58b8e5-c6ad-4a2a-8342-4190687cbf4a')
var contributor = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')

resource issueUploadTokens 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(account.id, workerPrincipalId, delegator)
  scope: account
  properties: {
    principalId: workerPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: delegator
  }
}

resource manageOriginals 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(originals.id, workerPrincipalId, contributor)
  scope: originals
  properties: {
    principalId: workerPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: contributor
  }
}

resource manageRenditions 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(renditions.id, workerPrincipalId, contributor)
  scope: renditions
  properties: {
    principalId: workerPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: contributor
  }
}

output blobEndpoint string = account.properties.primaryEndpoints.blob
output originalsContainer string = originals.name
output renditionsContainer string = renditions.name
