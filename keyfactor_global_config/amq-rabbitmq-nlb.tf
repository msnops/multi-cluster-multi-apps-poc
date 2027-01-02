# Custom domain for Amazon MQ for RabbitMQ: client --TLS(your cert)--> NLB --TLS(AWS cert)--> broker
# Apply AFTER the certificate pipeline has imported the certificate into ACM in this region.

variable "name"       { type = string }        # e.g. rabbitmq-nonprod
variable "fqdn"       { type = string }        # the common_name in shared_certs
variable "vpc_id"     { type = string }
variable "subnet_ids" { type = list(string) }  # private subnets
variable "zone_id"    { type = string }        # Route 53 hosted zone for the fqdn
variable "broker_ips" { type = list(string) }  # nslookup <broker endpoint host name>

data "aws_acm_certificate" "mq" {
  domain      = var.fqdn
  types       = ["IMPORTED"]
  statuses    = ["ISSUED"]
  most_recent = true
}

resource "aws_lb" "mq" {
  name                             = var.name
  internal                         = true
  load_balancer_type               = "network"
  subnets                          = var.subnet_ids
  enable_cross_zone_load_balancing = true
}

locals {
  ports = { amqps = 5671, console = 443 }
}

resource "aws_lb_target_group" "mq" {
  for_each    = local.ports
  name        = "${var.name}-${each.key}"
  port        = each.value
  protocol    = "TLS"
  target_type = "ip"
  vpc_id      = var.vpc_id

  health_check {
    protocol = "TCP"
    port     = "443"
  }
}

resource "aws_lb_target_group_attachment" "mq" {
  for_each = {
    for pair in setproduct(keys(local.ports), var.broker_ips) :
    "${pair[0]}-${pair[1]}" => { listener = pair[0], ip = pair[1] }
  }
  target_group_arn = aws_lb_target_group.mq[each.value.listener].arn
  target_id        = each.value.ip
  port             = local.ports[each.value.listener]
}

resource "aws_lb_listener" "mq" {
  for_each          = local.ports
  load_balancer_arn = aws_lb.mq.arn
  port              = each.value
  protocol          = "TLS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = data.aws_acm_certificate.mq.arn   # renewals re-import on this same ARN

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.mq[each.key].arn
  }
}

resource "aws_route53_record" "mq" {
  zone_id = var.zone_id
  name    = var.fqdn
  type    = "A"

  alias {
    name                   = aws_lb.mq.dns_name
    zone_id                = aws_lb.mq.zone_id
    evaluate_target_health = true
  }
}
