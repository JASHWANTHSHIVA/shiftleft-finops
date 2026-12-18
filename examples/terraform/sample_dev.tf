resource "azurerm_linux_virtual_machine" "api" {
  name     = "finops-dev-api"
  location = "eastus"
  size     = "Standard_B2s"

  tags = {
    owner       = "platform-team"
    cost_center = "cc-101"
    environment = "dev"
  }
}