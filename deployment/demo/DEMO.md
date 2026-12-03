# AWS demo walkthrough

Verified on AWS Singapore on 3 December 2026 using the application's browser UI.

1. Sign in through Cognito and select Atlas Operations.
2. Ask **“Are receipts required for travel expenses?”** and open the cited policy.
3. Choose **Bantuan penggantian biaya**, select the trip and upload the receipt.
4. Ask the agent to prepare a **SGD 125.00** reimbursement draft.
5. Open the editable form, review the policy preview, and confirm submission.
6. Sign in as the designated approver, review the claim, and confirm approval.
7. Return to the employee's claim page to see its approved status.

The flow uses Amazon Bedrock, EKS, CloudFront, Cognito, S3, GuardDuty and EKS Pod
Identity. Policy retrieval, file inspection, draft preparation, submission and
approval use the deployed services and their database records.

## Application interface

The reimbursement workspace groups the claim total, expense lines, receipts,
policy rules and approval stages in one view.

![Reimbursement workspace](../../docs/product-tour/reimbursement-detail.png)

Use the [session guide](README.md) to deploy the flow again from the saved images.
Demo URLs and sign-in details are generated privately for each session.
