from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError


class VehicleAssignmentWizard(models.TransientModel):
    _name = 'top.vehicle.assignment.wizard'
    _description = 'Vehicle & Driver Assignment Wizard'

    request_id = fields.Many2one(
        'top.transport.request',
        string='Transport Request',
        required=True,
    )
    requester_id = fields.Many2one(related='request_id.requester_id', string='Requester', readonly=True)
    origin = fields.Char(related='request_id.origin', string='Origin', readonly=True)
    destination = fields.Char(related='request_id.destination', string='Destination', readonly=True)
    required_date = fields.Datetime(related='request_id.required_date', string='From', readonly=True)
    return_date = fields.Datetime(related='request_id.return_date', string='To', readonly=True)
    vehicle_type_id = fields.Many2one(related='request_id.vehicle_type_id', string='Requested Vehicle Type', readonly=True)

    fleet_order_type_id = fields.Many2one(
        'approval.request',
        related='request_id.fleet_order_type_id',
        string='Fleet Order Type',
        readonly=True,
    )
    vehicle_id = fields.Many2one(
        'fleet.vehicle',
        string='Vehicle to Assign',
        required=True,
    )
    vehicle_status_info = fields.Char(string='Vehicle Status', readonly=True)
    vehicle_service_info = fields.Char(string='Maintenance & Service', readonly=True)

    driver_id = fields.Many2one(
        'hr.employee',
        string='Primary Driver',
        required=True,
        domain="[('job_id.name', 'ilike', 'driver')]",
    )
    driver_status_info = fields.Char(string='Driver Status', readonly=True)
    driver_license_info = fields.Char(string='License & Compliance', readonly=True)

    backup_driver_id = fields.Many2one(
        'hr.employee',
        string='Backup Driver',
        domain="['|', ('is_driver', '=', True), ('job_id.name', 'ilike', 'driver')]",
    )
    trip_coordinator_id = fields.Many2one(
        'res.users',
        string='Trip Coordinator',
        default=lambda self: self.env.user,
    )
    trip_type_id = fields.Many2one(
        'top.transport.request.type',
        string='Trip Type',
    )
    planned_distance = fields.Float(string='Planned Distance (km)')
    planned_duration = fields.Float(string='Planned Duration (Hours)')
    special_instructions = fields.Text(string='Special Instructions')

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        req_id = res.get('request_id') or self.env.context.get('default_request_id')
        if req_id:
            req = self.env['top.transport.request'].browse(req_id)
            if 'trip_type_id' in fields_list and req.trip_type_id and not res.get('trip_type_id'):
                res['trip_type_id'] = req.trip_type_id.id
        return res

    @api.onchange('request_id')
    def _onchange_request_id(self):
        if self.request_id and self.request_id.trip_type_id:
            self.trip_type_id = self.request_id.trip_type_id

    @api.onchange('vehicle_id')
    def _onchange_vehicle_id(self):
        if self.vehicle_id:
            assigned_driver = getattr(self.vehicle_id, 'driver_employee_id', False)
            if not assigned_driver and self.vehicle_id.driver_id:
                assigned_driver = self.env['hr.employee'].search(
                    [('work_contact_id', '=', self.vehicle_id.driver_id.id)],
                    limit=1,
                )
            if assigned_driver:
                self.driver_id = assigned_driver
                self._onchange_driver_id()
            else:
                self.driver_id = False
                self.driver_status_info = False
                self.driver_license_info = False
        if self.vehicle_id and self.request_id:
            ok, msg = self.vehicle_id.check_availability(
                self.request_id.required_date, self.request_id.return_date
            )
            self.vehicle_status_info = _("Available") if ok else msg
            service_parts = []
            if self.vehicle_id.last_service_date:
                service_parts.append(_("Last Service: %s") % self.vehicle_id.last_service_date)
            if self.vehicle_id.next_service_date:
                service_parts.append(_("Next Due: %s") % self.vehicle_id.next_service_date)
            if self.vehicle_id.is_service_due:
                service_parts.append(_("⚠️ SERVICE OVERDUE"))
            self.vehicle_service_info = " | ".join(service_parts) or _("Service records up to date")

    @api.onchange('driver_id')
    def _onchange_driver_id(self):
        if self.driver_id and self.request_id:
            ok, msg = self.driver_id.check_availability(
                self.request_id.required_date, self.request_id.return_date
            )
            self.driver_status_info = _("Available") if ok else msg
            if self.driver_id.license_expiry_date:
                expired = self.driver_id.is_license_expired
                self.driver_license_info = (_("⚠️ Expired on %s") if expired else _("Valid until %s")) % self.driver_id.license_expiry_date
            else:
                self.driver_license_info = _("No Expiry Date Recorded")

    def action_confirm_assignment(self):
        self.ensure_one()
        req = self.request_id

        # Section 12 Validation: Vehicle
        v_ok, v_msg = self.vehicle_id.check_availability(req.required_date, req.return_date)
        if not v_ok:
            raise ValidationError(_("Vehicle Assignment Error: %s") % v_msg)

        # Section 12 Validation: Driver
        d_ok, d_msg = self.driver_id.check_availability(req.required_date, req.return_date)
        if not d_ok:
            raise ValidationError(_("Driver Assignment Error: %s") % d_msg)

        # Check backup driver if selected
        if self.backup_driver_id:
            if self.backup_driver_id.id == self.driver_id.id:
                raise ValidationError(_("Primary driver and backup driver cannot be the same person."))
            b_ok, b_msg = self.backup_driver_id.check_availability(req.required_date, req.return_date)
            if not b_ok:
                raise ValidationError(_("Backup Driver Assignment Error: %s") % b_msg)

        # Emergency bypass handling
        post_trip = False
        if req.priority == 'emergency' and req.state in ['draft', 'submitted', 'under_review']:
            post_trip = True

        # Create Trip record
        trip_vals = {
            'request_id': req.id,
            'request_ids': [(4, req.id)],
            'fleet_order_type_id': req.fleet_order_type_id.id if req.fleet_order_type_id else False,
            'vehicle_id': self.vehicle_id.id,
            'driver_id': self.driver_id.id,
            'backup_driver_id': self.backup_driver_id.id if self.backup_driver_id else False,
            'trip_coordinator_id': self.trip_coordinator_id.id if self.trip_coordinator_id else self.env.user.id,
            'trip_type_id': self.trip_type_id.id if self.trip_type_id else (req.trip_type_id.id if req.trip_type_id else False),
            'inspection_id': self.vehicle_id.last_inspection_id.id if self.vehicle_id.last_inspection_id else False,
            'origin_location_id': req.origin_location_id.id if req.origin_location_id else False,
            'destination_location_id': req.destination_location_id.id if req.destination_location_id else False,
            'origin': req.origin,
            'destination': req.destination,
            'planned_departure': req.required_date,
            'planned_arrival': req.return_date,
            'planned_distance': self.planned_distance,
            'planned_duration': self.planned_duration,
            'purpose': req.purpose,
            'special_instructions': self.special_instructions,
            'cargo_required': req.cargo_required,
            'cargo_load_type': req.cargo_load_type,
            'cargo_product_id': req.cargo_product_id.id if req.cargo_product_id else False,
            'cargo_loading_type_desc': req.cargo_loading_type_desc,
            'cargo_location_description': req.cargo_location_description,
            'cargo_approver_id': req.cargo_approver_id.id if req.cargo_approver_id else False,
            'cargo_amount_qty': req.cargo_amount_qty,
            'cargo_uom_id': req.cargo_uom_id.id if req.cargo_uom_id else False,
            'cargo_tariff_unit_price': req.cargo_tariff_unit_price,
            'cargo_load_capacity': req.cargo_load_capacity,
            'cargo_capacity_uom_id': req.cargo_capacity_uom_id.id if req.cargo_capacity_uom_id else False,
            'cargo_description': req.cargo_description,
            'state': 'ready',
        }
        trip = self.env['top.fleet.trip'].create(trip_vals)

        # Copy multi-stop waypoints from request to trip
        seq = 10
        if req.stop_ids:
            for st in req.stop_ids:
                self.env['top.fleet.trip.waypoint'].create({
                    'trip_id': trip.id,
                    'sequence': seq,
                    'location_id': st.location_id.id if st.location_id else False,
                    'location_name': st.location_name,
                    'stop_type': st.stop_type,
                    'request_id': req.id,
                    'cargo_or_passenger_notes': st.cargo_or_passenger_notes,
                    'notes': st.notes,
                    'state': 'pending',
                })
                seq += 10

        # Update Request status and metadata
        req_vals = {
            'assigned_vehicle_id': self.vehicle_id.id,
            'assigned_driver_id': self.driver_id.id,
            'backup_driver_id': self.backup_driver_id.id if self.backup_driver_id else False,
            'trip_id': trip.id,
            'state': 'assigned',
            'post_trip_review_required': post_trip,
        }
        if req.state in ['draft', 'submitted', 'under_review']:
            req_vals['approved_by_id'] = self.env.user.id
            req_vals['approval_date'] = fields.Datetime.now()

        req.write(req_vals)

        # Update resource statuses
        self.vehicle_id.write({'operational_status': 'assigned'})
        self.driver_id.write({'driver_status': 'assigned'})
        if self.backup_driver_id:
            self.backup_driver_id.write({'driver_status': 'assigned'})

        req.message_post(
            body=_("Vehicle <strong>%s</strong> and Driver <strong>%s</strong> assigned. Trip generated: <a href='#' data-oe-model='top.fleet.trip' data-oe-id='%s'>%s</a>") % (
                self.vehicle_id.name, self.driver_id.name, trip.id, trip.name
            )
        )

        # Section 50: Send "Vehicle Assigned" notification
        template_assigned = self.env.ref('top_logistics_fleet.mail_template_vehicle_assigned', raise_if_not_found=False)
        if template_assigned:
            template_assigned.send_mail(req.id, force_send=False)

        activity_assigned = self.env.ref('top_logistics_fleet.mail_act_vehicle_assigned', raise_if_not_found=False)
        if activity_assigned and req.requester_id:
            req.activity_schedule(
                'top_logistics_fleet.mail_act_vehicle_assigned',
                summary=_("Vehicle %s and Driver %s Assigned to Request %s") % (self.vehicle_id.name, self.driver_id.name, req.name),
                user_id=req.requester_id.id,
            )

        return {
            'name': _('Trip Details'),
            'type': 'ir.actions.act_window',
            'res_model': 'top.fleet.trip',
            'res_id': trip.id,
            'view_mode': 'form',
            'target': 'current',
        }
