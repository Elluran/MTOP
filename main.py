import pprint as pp
import toml

from auth import auth
import jobs
import prints
import allocations


with open('creds.toml', 'r') as file:
    config = toml.load(file)

client_id = config.get('client_id')
client_secret = config.get('client_secret')
workspace_api_key = config.get('workspace_api_key')
workspace_id = config.get('workspace_id')

allocation_id = "3b7331f1-9c58-4406-8fbb-bc7cfe063ffb"

result = auth(client_id=client_id, client_secret=client_secret)
access_token = result["token"]["access_token"]


result = allocations.get_allocation_status(
        allocation_id=allocation_id,
        access_token=access_token,
        api_key=workspace_api_key,
        workspace_id=workspace_id
    )

prints.print_gpu_usage_bar(result)

result = jobs.list_jobs(
        access_token=access_token, 
        api_key=workspace_api_key, 
        workspace_id=workspace_id,
        region="SR008",
        status=["Running", "Pending"]
    )


prints.print_jobs_table(result["jobs"])

# pp.pprint(
#     allocations.get_allocations(
#         access_token=access_token,
#         api_key=workspace_api_key,
#         workspace_id=workspace_id
#     )
# )

# print(
#     allocations.get_allocation_status(
#         allocation_id="3b7331f1-9c58-4406-8fbb-bc7cfe063ffb",
#         access_token=access_token,
#         api_key=workspace_api_key,
#         workspace_id=workspace_id
#     )
# )

# print(
#     jobs.delete_job(
#         job_name="lm-mpi-job-1ffaf4a2-aa23-4880-a65f-05490ee813a4",
#         region="SR008",
#         access_token=access_token,
#         api_key=workspace_api_key,
#         workspace_id=workspace_id
#     )
# )
