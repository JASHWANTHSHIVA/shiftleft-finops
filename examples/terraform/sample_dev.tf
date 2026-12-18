resource "azurerm_linux_virtual_machine" "gpu_dev" {
  name     = "finops-dev-gpu"
  location = "eastus"
  size     = "Standard_NC24ads_A100_v4"

  tags = {
    owner       = "ml-team"
    cost_center = "cc-202"
    environment = "dev"
  }
}