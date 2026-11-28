terraform {
  backend "local" {
    path = "dev.tfstate"
  }
}
output "x" {
  value = 1
}
