"""Install-time setup for goods_transport.

Runs the transport masters first, then the Transport User role (which needs
the workspace it attaches visibility to), then the driver-payroll layer,
which needs HRMS (Salary Component, Salary Structure) to be present.
"""

from goods_transport.patches.v1_3.add_trip_gps_unique_index import execute as add_trip_gps_unique_index
from goods_transport.setup.install_accounting_dimensions import install_transport_accounting_dimensions
from goods_transport.setup.install_custom_fields import install_transport_custom_fields
from goods_transport.setup.install_driver_documents import execute as install_driver_documents
from goods_transport.setup.install_dashboard import install_transport_dashboard
from goods_transport.setup.install_fleet_maintenance_fields import execute as install_fleet_maintenance_fields
from goods_transport.setup.install_trip_inspection_fields import execute as install_trip_inspection_fields
from goods_transport.setup.install_traccar_fields import execute as install_traccar_fields
from goods_transport.setup.install_fuel_fields import execute as install_fuel_fields
from goods_transport.setup.install_fleet_driver import execute as install_fleet_driver
from goods_transport.setup.install_masters import install_transport_masters
from goods_transport.setup.install_pay_rules import install_default_pay_rules
from goods_transport.setup.install_payroll_custom_fields import install_payroll_custom_fields
from goods_transport.setup.install_payroll_workspace import install_payroll_workspace
from goods_transport.setup.install_print_format import install_all_print_formats
from goods_transport.setup.install_salary_components import (
	install_driver_advance_accounts,
	install_driver_salary_components,
	install_driver_salary_structure,
)
from goods_transport.setup.install_transport_user import install_transport_user_role
from goods_transport.setup.install_workspace import install_goods_transport_workspace


def after_install():
	install_transport_masters()
	install_transport_custom_fields()
	install_driver_documents()
	install_fuel_fields()
	install_fleet_maintenance_fields()
	install_trip_inspection_fields()
	install_traccar_fields()
	add_trip_gps_unique_index()
	install_all_print_formats()
	install_transport_accounting_dimensions()
	install_transport_dashboard()
	install_goods_transport_workspace()
	# Role after workspace so the workspace exists when we attach role visibility.
	install_transport_user_role()
	install_fleet_driver()
	install_driver_payroll()


def install_driver_payroll():
	"""Driver payroll layer. Requires HRMS."""
	install_payroll_custom_fields()
	install_driver_advance_accounts()
	install_driver_salary_components()
	install_driver_salary_structure()
	install_default_pay_rules()
	install_payroll_workspace()
