resource "aws_db_instance" "db" {
  engine   = "postgres"
  password = "tf-example-password"
}
